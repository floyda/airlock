from pathlib import Path

import signal
import sqlite3
import subprocess
import sys
import time

import pytest

from airlock_engine import checks, cli, control, forge, report, watch
from airlock_engine.context import Services
from engine_helpers import LANES, FakeSandboxes, commits

MET = {"AC-01": "met", "AC-02": "met"}
HALF = {"AC-01": "met", "AC-02": "not_met"}


@pytest.fixture
def box(tmp_path, monkeypatch):
    box = FakeSandboxes(tmp_path / "sandboxes")
    monkeypatch.setattr(cli, "SERVICES", Services(sandboxes=box, forge=forge.Local(sleep=lambda seconds: None)))
    return box


@pytest.fixture
def airlock(project, capsys):
    def call(command: str, *args: str) -> tuple[int, str, str]:
        code = cli.main([command, "--lanes", str(project / "lanes.yaml"), *args])
        captured = capsys.readouterr()
        return code, captured.out, captured.err
    return call


def test_check_says_nothing_is_wrong_or_lists_what_is(airlock, project):
    code, out, err = airlock("check")
    assert code == 0 and "nothing wrong" in out and err == ""
    (project / "lanes.yaml").write_text(LANES.replace("- {stage: prepare}", "- {stage: polish}"))
    code, out, err = airlock("check")
    assert code == 2 and out == "" and "unknown stage polish" in err


def test_run_shows_the_run_as_it_happens_and_exits_0_when_it_passes(airlock, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    code, out, err = airlock("run", "--lane", "toy", "--once")
    lines = out.splitlines()
    assert code == 0 and lines[-1] == "T-001-1: passed"
    shown = [line[10:].strip() for line in lines[:-1]]   # past the time and the two-column marker
    assert shown[0] == "run started: ticket T-001, lane toy"
    assert "iteration 1  implement (fresh)  started" in shown and "bash   sh build.sh" in shown
    assert shown.index("bash   sh build.sh") < shown.index("iteration 1  collect  started")
    assert shown[-1] == "result: passed"


def test_quiet_prints_only_the_result(airlock, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert airlock("run", "--lane", "toy", "--once", "--quiet") == (0, "T-001-1: passed\n", "")


def test_a_failed_run_exits_1_and_a_stopped_one_2(airlock, box):
    box.rounds += [commits("a.py"), commits("b.py", message="m-2"), commits("c.py", message="m-3")]
    box.cards += [HALF, HALF, HALF]
    assert airlock("run", "--lane", "toy", "--once", "--quiet") == (1, "T-001-1: failed: attempts_exhausted\n", "")
    box.rounds.append(commits("a.py"))
    box.cards.append({"AC-01": "met", "AC-02": "error"})
    assert airlock("run", "--lane", "toy", "T-001", "--quiet") == (2, "T-001-2: stopped: filter gave untestable\n", "")


def test_a_run_that_cannot_start_exits_2_and_says_why(airlock, box):
    code, out, err = airlock("run", "--lane", "other")
    assert (code, out) == (2, "") and "there is no lane other" in err
    code, out, err = airlock("run", "--lane", "toy", "T-404")
    assert (code, out) == (2, "") and "there is no ticket T-404" in err


def test_the_reading_commands(airlock, box):
    code, out, err = airlock("status")
    assert code == 2 and "there are no runs yet" in err
    assert airlock("list")[1] == "toy\n  T-001  Write the thing  none\n"
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    airlock("run", "--lane", "toy", "--once", "--quiet")
    code, out, err = airlock("status")
    assert code == 0 and out.startswith("T-001-1  toy  passed\n")
    code, out, err = airlock("report", "T-001-1")
    assert code == 0 and "iteration 1" in out and "implement (fresh)" in out and out.count("$0.10") == 2
    assert "passed (T-001-1)" in airlock("list")[1]
    code, out, err = airlock("watch", "T-001-1")
    assert code == 0 and out.startswith("T-001-1  toy  passed\n") and "result: passed" in out
    code, out, err = airlock("report", "T-009-1")
    assert code == 2 and "there is no run T-009-1" in err


def test_the_viewers_say_so_plainly_when_there_is_no_ledger(airlock, project):
    for command in ("status", "watch"):
        code, out, err = airlock(command)
        assert (code, out) == (2, "") and "there are no runs yet" in err
    code, out, err = airlock("report", "T-001-1")
    assert (code, out) == (2, "") and "there is no run T-001-1" in err
    assert not (project / ".airlock" / "ledger.db").exists()   # looking never creates it


def test_the_viewers_never_write_to_the_ledger(airlock, box, project):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    airlock("run", "--lane", "toy", "--once", "--quiet")
    db = project / ".airlock" / "ledger.db"
    before = db.read_bytes()
    for command, args in (("status", ()), ("watch", ()), ("report", ("T-001-1",)), ("list", ())):
        assert airlock(command, *args)[0] == 0
    assert db.read_bytes() == before


def test_report_on_a_metered_run_shows_the_meters_total_and_with_the_meter_down_still_reports_and_writes_nothing(
        airlock, box, project):
    from engine_helpers import FakeMeter

    def spends(repo, command):
        cli.SERVICES.meter.usd = 0.40
        return commits("thing.py")(repo, command)

    (project / "lanes.yaml").write_text(LANES.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}"))
    cli.SERVICES.meter = FakeMeter()
    box.rounds.append(spends)
    box.cards.append(MET)
    assert airlock("run", "--lane", "toy", "--once", "--quiet")[0] == 0
    code, out, _ = airlock("report", "T-001-1")
    assert code == 0 and "The meter's total for the run, over all days: $0.40; the ledger's: $0.40." in out
    db = project / ".airlock" / "ledger.db"
    before = db.read_bytes()
    cli.SERVICES.meter.down = True
    code, out, _ = airlock("report", "T-001-1")
    assert code == 0 and "the meter did not answer; the ledger's: $0.40." in out and db.read_bytes() == before


def test_a_lane_file_that_is_missing_or_wrong_is_a_message_not_a_traceback(airlock, project, capsys):
    (project / "lanes.yaml").write_text("version: 1\nlanes: [")
    for command, args in (("status", ()), ("list", ()), ("run", ("--lane", "toy")), ("resume", ("T-001-1",))):
        code, out, err = airlock(command, *args)
        assert code == 2 and out == "" and err.strip() and "Traceback" not in err
    assert cli.main(["check", "--lanes", str(project / "nothing.yaml")]) == 2
    assert "nothing.yaml" in capsys.readouterr().err


def test_a_ticket_that_cannot_be_read_is_a_message_too(airlock, project):
    (project / "tickets" / "T-002.md").write_text("no header here\n")
    code, out, err = airlock("run", "--lane", "toy", "--once")
    assert (code, out) == (2, "") and "T-002.md" in err and "Traceback" not in err
    code, out, err = airlock("list")
    assert code == 0 and "T-002.md  cannot be read" in out


def test_a_run_that_another_runner_holds_is_busy(airlock, box, project):
    box.rounds.append(commits("thing.py"))
    box.cards += [RuntimeError("killed")]
    with pytest.raises(RuntimeError):
        airlock("run", "--lane", "toy", "--once", "--quiet")
    with control.locked(project / ".airlock" / "runs" / "T-001-1"):
        code, out, err = airlock("resume", "T-001-1", "--quiet")
    assert (code, out) == (2, "") and "another runner is working on T-001-1" in err


def test_resume_carries_on_a_run_that_was_cut_short(airlock, box):
    box.rounds.append(commits("thing.py"))
    box.cards += [RuntimeError("killed"), MET]
    with pytest.raises(RuntimeError):
        airlock("run", "--lane", "toy", "--once", "--quiet")
    assert airlock("status")[1].splitlines()[0] == "T-001-1  toy  interrupted"
    code, out, err = airlock("resume", "T-001-1")
    assert code == 0 and out.splitlines()[-1] == "T-001-1: passed"
    assert "implement (fresh)  started" not in out and "iteration 1  validate  started" in out   # only what is new
    assert airlock("resume", "T-001-1")[0] == 2


def test_resume_of_an_unknown_run_is_a_message(airlock, box):
    code, out, err = airlock("resume", "T-001-1")
    assert (code, out) == (2, "") and "there is no run T-001-1" in err


def test_the_toys_own_lane_file_is_sound():
    toy = Path(__file__).resolve().parents[2] / "examples" / "toy"
    found = checks.problems(toy / "lanes.yaml")
    # The credential files (claude-token, api-key) are the user's own and may not exist on this machine.
    assert all("credential file not found" in problem for problem in found), found


def _passed_run(airlock, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    airlock("run", "--lane", "toy", "--once", "--quiet")


def _interrupt(*args, **kwargs):
    raise KeyboardInterrupt


def test_ctrl_c_gives_run_and_resume_the_resume_advice(airlock, box, monkeypatch):
    monkeypatch.setattr(control, "start", _interrupt)
    code, out, err = airlock("run", "--lane", "toy", "--once")
    assert code == 2 and "airlock resume" in err
    monkeypatch.setattr(control, "resume", _interrupt)
    code, out, err = airlock("resume", "T-001-1")
    assert code == 2 and "airlock resume" in err


def test_ctrl_c_ends_a_watch_quietly_and_the_others_without_advice(airlock, box, monkeypatch):
    _passed_run(airlock, box)
    monkeypatch.setattr(watch, "follow", _interrupt)
    assert airlock("watch")[0] == 0 and airlock("watch")[2] == ""
    monkeypatch.setattr(report, "status_text", _interrupt)
    monkeypatch.setattr(report, "report_text", _interrupt)
    monkeypatch.setattr(report, "list_text", _interrupt)
    monkeypatch.setattr(checks, "problems", _interrupt)
    for command, args in (("status", ()), ("report", ("T-001-1",)), ("list", ()), ("check", ())):
        code, out, err = airlock(command, *args)
        assert code == 2 and err.strip() and "resume" not in err


def _broken(*args, **kwargs):
    raise sqlite3.OperationalError("disk is full")


def test_a_ledger_that_cannot_be_written_is_not_said_to_be_unreadable(airlock, box, monkeypatch):
    monkeypatch.setattr(control, "start", _broken)
    code, out, err = airlock("run", "--lane", "toy", "--once")
    assert code == 2 and "the ledger could not be used" in err and "disk is full" in err
    monkeypatch.setattr(control, "resume", _broken)
    assert "the ledger could not be used" in airlock("resume", "T-001-1")[2]
    monkeypatch.setattr(report, "list_text", _broken)
    code, out, err = airlock("list")
    assert code == 2 and "the ledger cannot be read" in err


def test_a_live_view_that_fails_says_so_and_the_run_goes_on(airlock, box, monkeypatch):
    monkeypatch.setattr(watch, "follow", _broken)
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    code, out, err = airlock("run", "--lane", "toy", "--once")
    lines = out.splitlines()
    assert code == 0 and lines[-1] == "T-001-1: passed"
    assert any(line[8:11] == " ~ " and "live view stopped" in line and "airlock watch" in line for line in lines)


def test_resume_quiet_prints_only_the_result(airlock, box):
    box.rounds.append(commits("thing.py"))
    box.cards += [RuntimeError("killed"), MET]
    with pytest.raises(RuntimeError):
        airlock("run", "--lane", "toy", "--once", "--quiet")
    assert airlock("resume", "T-001-1", "--quiet") == (0, "T-001-1: passed\n", "")


def test_a_refused_resume_returns_promptly_with_the_live_view_on(airlock, box):
    _passed_run(airlock, box)
    started = time.monotonic()
    code, out, err = airlock("resume", "T-001-1")
    assert code == 2 and out == "" and "has ended" in err
    assert time.monotonic() - started < 3


def test_closing_the_terminal_ends_a_run_like_sigterm(tmp_path):
    """SIGHUP becomes an exit, so the runner's own clean-up closes the worker sandbox on the way out."""
    script = ("import signal, sys, os\nfrom airlock_engine import cli\n"
              "def held(args):\n"
              "    try:\n"
              "        os.kill(os.getpid(), signal.SIGHUP)\n"
              "    finally:\n"
              "        print('cleaned up', flush=True)\n"
              "cli._main = held\n"
              "raise SystemExit(cli.main(['list']))\n")
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
    assert done.returncode == 128 + signal.SIGHUP and done.stdout == "cleaned up\n"


def test_check_prints_notes_after_nothing_wrong_and_they_do_not_change_its_status(airlock, monkeypatch):
    monkeypatch.setattr(checks, "notes", lambda path: ["lane toy: something to know"])
    code, out, err = airlock("check")
    first, *rest = out.splitlines()
    assert code == 0 and first.endswith("nothing wrong") and rest == ["note: lane toy: something to know"] and err == ""


def test_run_prints_the_results_reason_as_one_plain_line(airlock, box, monkeypatch):
    monkeypatch.setattr(control, "start", lambda *args, **kwargs: ("T-001-1", "stopped", "sandbox_failed: \x1b[2Jgone\nand more"))
    code, out, err = airlock("run", "--lane", "toy", "--once", "--quiet")
    assert code == 2 and "\x1b" not in out + err and "and more" not in out + err and "sandbox_failed:" in out + err


def test_images_builds_the_lane_s_two_definitions_from_the_base_branch_and_prints_their_names(project, monkeypatch, capsys):
    from engine_helpers import with_images
    with_images(project, monkeypatch)
    built: list[str] = []
    monkeypatch.setattr(cli.layers, "build", lambda text, base=None, arg="AIRLOCK_BASE": built.append(text) or f"airlock-layer:{len(built)}")
    assert cli.main(["images", "--lanes", str(project / "lanes.yaml"), "--lane", "toy"]) == 0
    assert capsys.readouterr().out == "dev: airlock-layer:1\nrun: airlock-layer:2\n"
    assert "echo dev" in built[0] and "echo dev" not in built[1]


def test_images_says_what_stops_it_and_builds_nothing_more(project, monkeypatch, capsys):
    from engine_helpers import with_images
    with_images(project, monkeypatch)

    def refuse(text, base=None, arg="AIRLOCK_BASE"):
        raise cli.layers.LayerError("docker build ended with exit status 1")
    monkeypatch.setattr(cli.layers, "build", refuse)
    assert cli.main(["images", "--lanes", str(project / "lanes.yaml"), "--lane", "toy"]) == 2
    assert "lane toy: images.dev: docker build ended with exit status 1" in capsys.readouterr().err
    assert cli.main(["images", "--lanes", str(project / "lanes.yaml"), "--lane", "nope"]) == 2


def test_images_on_a_lane_with_none_says_so(project, capsys):
    assert cli.main(["images", "--lanes", str(project / "lanes.yaml"), "--lane", "toy"]) == 0
    assert capsys.readouterr().out == "lane toy names no images; its sandboxes start from the airlock base\n"


def test_images_says_so_in_one_line_when_gh_is_missing(project, monkeypatch, capsys):
    from engine_helpers import with_images
    from airlock_engine.faults import Fault
    with_images(project, monkeypatch)

    def no_gh(*args):
        raise Fault("misconfigured", "gh is not installed")
    monkeypatch.setattr(forge.Local, "read_file", no_gh)
    assert cli.main(["images", "--lanes", str(project / "lanes.yaml"), "--lane", "toy"]) == 2
    assert capsys.readouterr().err.splitlines() == [
        "lane toy: images.dev: images/dev.Dockerfile could not be read from the base branch: "
        "misconfigured: gh is not installed"]


def init(tmp_path, *extra: str, project: str = "project", lanes_file: str = "host/lanes.yaml") -> int:
    """airlock init with the project and the lane file in two places, as a person keeps them."""
    return cli.main(["init", str(tmp_path / project), "--lanes", str(tmp_path / lanes_file), *extra])


def written(folder) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def test_init_writes_the_project_s_files_into_the_project_and_the_host_s_files_beside_the_lane_file(tmp_path, capsys):
    from airlock_engine import contract
    assert init(tmp_path, "--lane", "thing") == 0
    project, host = tmp_path / "project", tmp_path / "host"
    assert written(project) == [".gitignore", "PROJECT-CONTRACT.md", "build.sh", "images/dev.Dockerfile",
                                "images/run.Dockerfile"]
    assert written(host) == ["lanes.yaml", "tickets/.gitkeep"]
    assert (project / "PROJECT-CONTRACT.md").read_text() == contract.document()
    assert (project / "images" / "dev.Dockerfile").read_text() == (project / "images" / "run.Dockerfile").read_text()
    assert (project / "images" / "dev.Dockerfile").read_text().startswith("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n")
    assert "no build yet" in (project / "build.sh").read_text()
    assert (project / ".gitignore").read_text() == ".airlock/\nout/\n"
    said = capsys.readouterr().out
    assert "next: build the base image once with `airlock-sandbox build-image`, then " in said
    assert str(project) in said.split("next:")[1] and str(host / "lanes.yaml") in said.split("next:")[1]


def test_the_lane_file_init_writes_loads_once_the_spec_and_the_hidden_tests_are_where_it_points(tmp_path):
    from airlock_engine import lanes
    assert init(tmp_path, "--lane", "thing") == 0
    (tmp_path / "spec").mkdir()
    (tmp_path / "holdouts").mkdir()
    (tmp_path / "holdouts" / "airlock.yaml").write_text("project: thing\ncriteria: [AC-01]\nentry_points: {}\n")
    config = lanes.load(tmp_path / "host" / "lanes.yaml")
    lane = config.lanes["thing"]
    assert lane.spec.resolve() == (tmp_path / "spec").resolve() and lane.tickets == (tmp_path / "host" / "tickets").resolve()
    assert lane.holdouts.resolve() == (tmp_path / "holdouts").resolve()
    assert lane.images.dev == "images/dev.Dockerfile" and lane.packages == () and lane.credential is None
    assert lanes.problems(config) == []


def test_init_s_lane_file_says_to_keep_the_host_s_files_outside_the_project_s_repository(tmp_path):
    assert init(tmp_path) == 0
    text = (tmp_path / "host" / "lanes.yaml").read_text()
    header = "".join(line for line in text.splitlines(True) if line.startswith("#"))
    assert "docs/interfaces.md" in header and "hidden tests' folder" in header and "ticket files" in header
    assert "Keep this file, the tickets folder and the hidden tests outside the project's repository, where no " \
           "worker's commit can change them" in " ".join(each.lstrip("# ") for each in header.splitlines())
    assert "a change to either in a pull request" not in header
    assert "spec:       ../spec                      # a folder on this machine, outside the project's repository" in text


def test_init_needs_to_be_told_where_the_lane_file_goes(tmp_path, capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["init", str(tmp_path / "project")])
    assert caught.value.code == 2 and not (tmp_path / "project").exists() and "--lanes" in capsys.readouterr().err


@pytest.mark.parametrize("lanes_file", ["host", ".", "host/..", "host/."])
def test_init_refuses_a_lane_file_path_that_names_no_file_and_writes_nothing(tmp_path, capsys, monkeypatch, lanes_file):
    (tmp_path / "host").mkdir()
    monkeypatch.chdir(tmp_path)
    assert cli.main(["init", str(tmp_path / "project"), "--lanes", lanes_file]) == 2
    assert not (tmp_path / "project").exists() and list((tmp_path / "host").iterdir()) == []
    assert "the lane file's path must name a file" in capsys.readouterr().err


@pytest.mark.parametrize("lanes_file", ["project/lanes.yaml", "project/host/lanes.yaml", "project/./x/../lanes.yaml"])
def test_init_refuses_a_lane_file_inside_the_project_and_writes_nothing(tmp_path, capsys, lanes_file):
    assert init(tmp_path, lanes_file=lanes_file) == 2
    assert not (tmp_path / "project").exists()
    assert "inside the project" in capsys.readouterr().err


def test_init_refuses_a_lane_file_inside_the_project_through_a_link(tmp_path, capsys):
    (tmp_path / "project").mkdir()
    (tmp_path / "host").symlink_to(tmp_path / "project")
    assert init(tmp_path) == 2
    assert list((tmp_path / "project").iterdir()) == [] and "inside the project" in capsys.readouterr().err


@pytest.mark.parametrize("there", ["host/lanes.yaml", "host/tickets/T-001.md", "host/tickets/.gitkeep"])
def test_init_never_writes_over_a_lane_file_or_a_tickets_folder_and_then_writes_nothing_in_the_project(
        tmp_path, capsys, there):
    (tmp_path / there).parent.mkdir(parents=True)
    (tmp_path / there).write_text("mine\n")
    assert init(tmp_path) == 2
    assert (tmp_path / there).read_text() == "mine\n" and not (tmp_path / "project").exists()
    assert written(tmp_path / "host") == [there.removeprefix("host/")]
    assert "already there" in capsys.readouterr().err


@pytest.mark.parametrize("there", ["build.sh", ".gitignore", "images/dev.Dockerfile"])
def test_init_never_writes_over_a_project_file_and_then_writes_nothing_beside_the_lane_file(tmp_path, capsys, there):
    (tmp_path / "project" / there).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "project" / there).write_text("mine\n")
    assert init(tmp_path) == 2
    assert (tmp_path / "project" / there).read_text() == "mine\n" and not (tmp_path / "host").exists()
    assert written(tmp_path / "project") == [there]
    assert f"{there} is already there" in capsys.readouterr().err


@pytest.mark.parametrize("blocker", ["project/images", "host/tickets", "host"])
def test_init_writes_nothing_anywhere_when_a_folder_it_needs_is_a_file(tmp_path, capsys, blocker):
    (tmp_path / blocker).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / blocker).write_text("mine\n")
    assert init(tmp_path) == 2
    assert written(tmp_path) == [blocker] and (tmp_path / blocker).read_text() == "mine\n"
    assert capsys.readouterr().err.strip() != ""


def test_init_writes_nothing_when_the_project_is_a_file(tmp_path, capsys):
    (tmp_path / "project").write_text("mine\n")
    assert init(tmp_path) == 2
    assert written(tmp_path) == ["project"] and "not a folder" in capsys.readouterr().err


@pytest.mark.parametrize("linked", ["project/images", "host/tickets"])
def test_init_does_not_follow_a_symbolic_link_out_of_either_place(tmp_path, capsys, linked):
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / linked).parent.mkdir(parents=True)
    (tmp_path / linked).symlink_to(outside)
    assert init(tmp_path) == 2
    assert list(outside.iterdir()) == [] and [p for p in tmp_path.rglob("*") if p.is_file()] == []
    assert "symbolic link" in capsys.readouterr().err


@pytest.mark.parametrize("linked", ["project", "host"])
def test_init_refuses_either_place_being_a_symbolic_link(tmp_path, capsys, linked):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / linked).symlink_to(real)
    assert init(tmp_path) == 2
    assert list(real.iterdir()) == [] and "symbolic link" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["yes", "on", "null", "123", "1.5", "0x1F", "~", "True"])
def test_init_refuses_a_lane_name_that_yaml_reads_as_something_else(tmp_path, capsys, name):
    assert init(tmp_path, "--lane", name) == 2
    assert not (tmp_path / "project").exists() and not (tmp_path / "host").exists()
    assert f"a lane's name must read as text in YAML: {name} does not" in capsys.readouterr().err


def test_init_writes_a_lane_file_with_exactly_the_lane_asked_for(tmp_path):
    from airlock_engine import lanes
    assert init(tmp_path, "--lane", "thing-2") == 0
    assert list(lanes.load(tmp_path / "host" / "lanes.yaml").lanes) == ["thing-2"]


def test_init_s_graph_hands_a_run_that_did_not_pass_back_to_a_person(tmp_path):
    from airlock_engine import graph, lanes
    assert init(tmp_path, "--lane", "thing") == 0
    config = lanes.load(tmp_path / "host" / "lanes.yaml")
    choice = graph.parse(config.graphs["default"])[-1]
    assert choice.exhausted == (graph.StageNode("hand_back", {}), graph.Fail("attempts_exhausted"))
    assert choice.stuck == (graph.StageNode("hand_back", {}), graph.Fail("worker_stuck"))


def test_feedback_carries_a_passed_run_on_and_shows_only_what_is_new(airlock, box, project):
    _passed_run(airlock, box)
    answer = project.parent / "answer.md"
    answer.write_text("Also print the total.\n")
    box.rounds.append(commits("more.py"))
    box.cards.append(MET)
    code, out, err = airlock("feedback", "T-001-1", str(answer))
    lines = out.splitlines()
    assert code == 0 and lines[-1] == "T-001-1: passed" and err == ""
    assert "iteration 1  implement (fresh)  started" not in out and "iteration 2  implement (fresh)  started" in out
    assert any(line.endswith("feedback given: round 2") for line in lines)
    assert airlock("status")[1].splitlines()[0] == "T-001-1  toy  passed  round 2 (feedback given)"
    assert airlock("report", "T-001-1")[1].splitlines()[0] == "T-001-1  toy  passed  round 2 (feedback given)"
    assert "T-001  Write the thing  passed (T-001-1, round 2)" in airlock("list")[1]


def test_feedback_that_is_refused_is_a_message_and_exits_2(airlock, box, project):
    answer = project.parent / "answer.md"
    answer.write_text("x\n")
    code, out, err = airlock("feedback", "T-001-1", str(answer))
    assert (code, out) == (2, "") and "there is no run T-001-1" in err
    _passed_run(airlock, box)
    answer.write_bytes(b"")
    code, out, err = airlock("feedback", "T-001-1", str(answer), "--quiet")
    assert (code, out) == (2, "") and "it is empty" in err


def test_feedback_quiet_prints_only_the_result(airlock, box, project):
    _passed_run(airlock, box)
    answer = project.parent / "answer.md"
    answer.write_text("Again.\n")
    box.rounds.append(commits("more.py"))
    box.cards.append(MET)
    assert airlock("feedback", "T-001-1", str(answer), "--quiet") == (0, "T-001-1: passed\n", "")


def test_a_run_of_one_round_shows_no_round():
    from airlock_engine.ledger import Event, Run
    log = [Event(1, "2026-12-08T10:00:00+00:00", "run_started", {"ticket": "T-001", "lane": "toy", "resumed": False})]
    assert report.status_text(Run("T-001-1", "T-001", "toy", "h", "t"), log, running=True).splitlines()[0] == \
        "T-001-1  toy  running"
    assert watch.event_line(Event(2, "2026-12-08T10:00:00+00:00", "feedback", {"round": 3}), None).endswith(
        "feedback given: round 3")


def test_airlock_images_builds_host_definitions_without_asking_the_forge(project, monkeypatch, capsys):
    from engine_helpers import with_host_images
    with_host_images(project, monkeypatch, base_arg="BASE_IMAGE")
    built: list = []
    monkeypatch.setattr(cli.layers, "build", lambda text, base=None, arg="AIRLOCK_BASE": built.append((text, arg)) or "airlock-layer:x")
    monkeypatch.setattr(cli.forge, "for_repo", lambda repo: (_ for _ in ()).throw(AssertionError("the forge was asked")))
    assert cli.main(["images", "--lanes", str(project / "lanes.yaml"), "--lane", "toy"]) == 0
    assert [arg for _, arg in built] == ["BASE_IMAGE", "BASE_IMAGE"] and "RUN echo dev" in built[0][0]


def test_init_no_contract_writes_nothing_into_the_repository(tmp_path):
    (tmp_path / "project").mkdir()
    assert init(tmp_path, "--no-contract") == 0
    assert written(tmp_path / "project") == []


def test_init_no_contract_writes_the_lane_file_and_tickets_folder_on_the_host(tmp_path, capsys):
    from airlock_engine import lanes
    assert init(tmp_path, "--no-contract", "--lane", "thing") == 0
    host = tmp_path / "host"
    assert written(host) == ["lanes.yaml", "tickets/.gitkeep"]
    text = (host / "lanes.yaml").read_text()
    assert "footprint:  {images: host}" in text and "PROJECT-CONTRACT.md" not in text
    (tmp_path / "spec").mkdir()
    (tmp_path / "holdouts").mkdir()
    lane = lanes.load(host / "lanes.yaml").lanes["thing"]
    assert lane.host_images and lane.images.dev == str((host / "images" / "dev.Dockerfile").resolve())
    assert "nothing was written into" in capsys.readouterr().out


def test_with_host_images_no_file_in_the_repository_names_the_base_argument(tmp_path):
    (tmp_path / "project").mkdir()
    assert init(tmp_path, "--no-contract") == 0
    assert not any("AIRLOCK_BASE" in path.read_text() for path in (tmp_path / "project").rglob("*") if path.is_file())


def test_init_without_the_flag_writes_the_skeleton_as_before(tmp_path):
    assert init(tmp_path) == 0
    assert written(tmp_path / "project") == [".gitignore", "PROJECT-CONTRACT.md", "build.sh", "images/dev.Dockerfile",
                                             "images/run.Dockerfile"]


# airlock notify --test

def _receiving(project, body=None) -> Path:
    from test_notify import RECORD, notifying
    return notifying(project, body or RECORD)


@pytest.mark.parametrize("kind", ["run_started", "attempt", "run_ended", "run_refused"])
def test_notify_test_sends_one_event_with_every_field_and_writes_nothing_to_the_ledger(airlock, project, kind):
    import json
    from airlock_engine import view
    file = _receiving(project)
    code, out, err = airlock("notify", "--test", "--lane", "toy", "--kind", kind)
    assert (code, out, err) == (0, "exit status 0\n", "")
    (said,) = [json.loads(line) for line in file.read_text().splitlines()]
    assert set(said) == view.FIELDS[kind] | {"test"} and said["test"] is True and said["run_id"] == "test"
    assert said["kind"] == kind and said["lane"] == "toy"
    assert not (project / ".airlock").exists()


def test_notify_test_sends_run_ended_unless_told_otherwise_and_leaves_a_ledger_as_it_was(airlock, project, box):
    import json
    file = _receiving(project)
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    airlock("run", "--lane", "toy", "--once", "--quiet")
    ledger = project / ".airlock" / "ledger.db"
    before, count = ledger.read_bytes(), len(file.read_text().splitlines())
    assert airlock("notify", "--test", "--lane", "toy")[0] == 0
    assert ledger.read_bytes() == before
    assert json.loads(file.read_text().splitlines()[count])["kind"] == "run_ended"


@pytest.mark.parametrize("body, said, code", [
    ("#!/bin/sh\nexit 5\n", "exit status 5\n", 1),
    ("#!/bin/sh\nsleep 60\n", "timed out\n", 1),
])
def test_notify_test_prints_the_receivers_exit_status_or_that_it_timed_out(airlock, project, monkeypatch, body, said, code):
    from airlock_engine import notify
    if said == "timed out\n":
        monkeypatch.setattr(notify, "LIMIT_S", 0.5)
    _receiving(project, body)
    assert airlock("notify", "--test", "--lane", "toy")[:2] == (code, said)


def test_notify_test_takes_an_agreement_lane(airlock, project):
    import json
    from test_agreement_lanes import AGREE, with_agree
    file = _receiving(project)
    (project / "secret").mkdir()
    (project / "secret" / "token").write_text("")
    (project / "secret" / "token").chmod(0o600)
    # The credential sits in a folder of its own: a receiver beside a credential file is refused.
    with_agree(project, AGREE.replace("file: token", "file: secret/token"), base=(project / "lanes.yaml").read_text())
    code, out, err = airlock("notify", "--test", "--lane", "agree-tests", "--kind", "agreement_handed_back")
    assert (code, out, err) == (0, "exit status 0\n", "")
    (said,) = [json.loads(line) for line in file.read_text().splitlines()]
    assert (said["kind"], said["lane"]) == ("agreement_handed_back", "agree-tests")


def test_notify_test_s_made_up_run_ended_carries_a_pull_request_address(airlock, project):
    import json
    file = _receiving(project)
    assert airlock("notify", "--test", "--lane", "toy")[0] == 0
    (said,) = [json.loads(line) for line in file.read_text().splitlines()]
    assert said["pull_request"] == {"url": "https://example.invalid/pull/1", "draft": True}


def test_notify_test_refuses_a_lane_file_with_no_receiver_or_a_refused_one(airlock, project):
    code, out, err = airlock("notify", "--test", "--lane", "toy")
    assert code == 2 and "names no notify receiver" in err
    _receiving(project)
    assert airlock("notify", "--test", "--lane", "nowhere")[0] == 2
    moved = project / "spec" / "hook"
    (project / "notify" / "hook").rename(moved)
    (project / "notify" / "hook").symlink_to(moved)
    code, out, err = airlock("notify", "--test", "--lane", "toy")
    assert code == 2 and "inside a lane's spec folder" in err and out == ""


def test_version_gives_both_versions_and_the_harness_s_hash(capsys):
    import airlock_engine
    import airlock_harness
    from airlock_harness.scorecard import source_hash
    with pytest.raises(SystemExit) as ended:
        cli.main(["--version"])
    assert ended.value.code == 0
    assert capsys.readouterr().out == (
        f"airlock {airlock_engine.__version__}\nharness {airlock_harness.__version__}\n"
        f"harness hash {source_hash()} (base images must be built for this one)\n")
