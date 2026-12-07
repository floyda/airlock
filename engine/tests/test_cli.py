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
    code, out, err = airlock("run", "--lane", "toy")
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
    assert airlock("run", "--lane", "toy", "--quiet") == (0, "T-001-1: passed\n", "")


def test_a_failed_run_exits_1_and_a_stopped_one_2(airlock, box):
    box.rounds += [commits("a.py"), commits("b.py", message="m-2"), commits("c.py", message="m-3")]
    box.cards += [HALF, HALF, HALF]
    assert airlock("run", "--lane", "toy", "--quiet") == (1, "T-001-1: failed: attempts_exhausted\n", "")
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
    airlock("run", "--lane", "toy", "--quiet")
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
    airlock("run", "--lane", "toy", "--quiet")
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
    assert airlock("run", "--lane", "toy", "--quiet")[0] == 0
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
    code, out, err = airlock("run", "--lane", "toy")
    assert (code, out) == (2, "") and "T-002.md" in err and "Traceback" not in err
    code, out, err = airlock("list")
    assert code == 0 and "T-002.md  cannot be read" in out


def test_a_run_that_another_runner_holds_is_busy(airlock, box, project):
    box.rounds.append(commits("thing.py"))
    box.cards += [RuntimeError("killed")]
    with pytest.raises(RuntimeError):
        airlock("run", "--lane", "toy", "--quiet")
    with control.locked(project / ".airlock" / "runs" / "T-001-1"):
        code, out, err = airlock("resume", "T-001-1", "--quiet")
    assert (code, out) == (2, "") and "another runner is working on T-001-1" in err


def test_resume_carries_on_a_run_that_was_cut_short(airlock, box):
    box.rounds.append(commits("thing.py"))
    box.cards += [RuntimeError("killed"), MET]
    with pytest.raises(RuntimeError):
        airlock("run", "--lane", "toy", "--quiet")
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
    airlock("run", "--lane", "toy", "--quiet")


def _interrupt(*args, **kwargs):
    raise KeyboardInterrupt


def test_ctrl_c_gives_run_and_resume_the_resume_advice(airlock, box, monkeypatch):
    monkeypatch.setattr(control, "start", _interrupt)
    code, out, err = airlock("run", "--lane", "toy")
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
    code, out, err = airlock("run", "--lane", "toy")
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
    code, out, err = airlock("run", "--lane", "toy")
    lines = out.splitlines()
    assert code == 0 and lines[-1] == "T-001-1: passed"
    assert any(line[8:11] == " ~ " and "live view stopped" in line and "airlock watch" in line for line in lines)


def test_resume_quiet_prints_only_the_result(airlock, box):
    box.rounds.append(commits("thing.py"))
    box.cards += [RuntimeError("killed"), MET]
    with pytest.raises(RuntimeError):
        airlock("run", "--lane", "toy", "--quiet")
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
    code, out, err = airlock("run", "--lane", "toy", "--quiet")
    assert code == 2 and "\x1b" not in out + err and "and more" not in out + err and "sandbox_failed:" in out + err


def test_images_builds_the_lane_s_two_definitions_from_the_base_branch_and_prints_their_names(project, monkeypatch, capsys):
    from engine_helpers import with_images
    with_images(project, monkeypatch)
    built: list[str] = []
    monkeypatch.setattr(cli.layers, "build", lambda text: built.append(text) or f"airlock-layer:{len(built)}")
    assert cli.main(["images", "--lanes", str(project / "lanes.yaml"), "--lane", "toy"]) == 0
    assert capsys.readouterr().out == "dev: airlock-layer:1\nrun: airlock-layer:2\n"
    assert "echo dev" in built[0] and "echo dev" not in built[1]


def test_images_says_what_stops_it_and_builds_nothing_more(project, monkeypatch, capsys):
    from engine_helpers import with_images
    with_images(project, monkeypatch)

    def refuse(text):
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


def test_init_writes_a_skeleton_that_loads_and_names_no_product(tmp_path, capsys):
    from airlock_engine import contract, lanes
    target = tmp_path / "new"
    assert cli.main(["init", str(target), "--lane", "thing"]) == 0
    assert sorted(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()) == [
        ".gitignore", "PROJECT-CONTRACT.md", "build.sh", "images/dev.Dockerfile", "images/run.Dockerfile",
        "lanes.yaml", "spec/.gitkeep", "tickets/.gitkeep"]
    lane = lanes.load(target / "lanes.yaml").lanes["thing"]
    assert lane.images.dev == "images/dev.Dockerfile" and lane.packages == () and lane.credential is None
    assert (target / "PROJECT-CONTRACT.md").read_text() == contract.document()
    assert (target / "images" / "dev.Dockerfile").read_text() == (target / "images" / "run.Dockerfile").read_text()
    assert (target / "images" / "dev.Dockerfile").read_text().startswith("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n")
    assert "no build yet" in (target / "build.sh").read_text()
    assert (target / ".gitignore").read_text() == ".airlock/\n"
    assert "next: build the base image once with `airlock-sandbox build-image`, then " in capsys.readouterr().out


def test_init_s_lane_file_points_a_newcomer_at_the_docs_and_says_it_is_the_host_s_instructions(tmp_path):
    assert cli.main(["init", str(tmp_path / "new")]) == 0
    header = "".join(line for line in (tmp_path / "new" / "lanes.yaml").read_text().splitlines(True)
                     if line.startswith("#"))
    assert "docs/interfaces.md" in header and "hidden tests' folder" in header and "ticket files" in header
    assert "the host's instructions" in header and "same care as a change to an image definition" in header


def test_init_never_writes_over_a_file_that_is_there(tmp_path, capsys):
    (tmp_path / "lanes.yaml").write_text("mine\n")
    assert cli.main(["init", str(tmp_path)]) == 2
    assert (tmp_path / "lanes.yaml").read_text() == "mine\n" and not (tmp_path / "build.sh").exists()
    assert "lanes.yaml is already there" in capsys.readouterr().err


def test_init_never_writes_over_a_gitignore_that_is_there(tmp_path, capsys):
    (tmp_path / ".gitignore").write_text("mine\n")
    assert cli.main(["init", str(tmp_path)]) == 2
    assert (tmp_path / ".gitignore").read_text() == "mine\n" and not (tmp_path / "lanes.yaml").exists()
    assert ".gitignore is already there" in capsys.readouterr().err


@pytest.mark.parametrize("blocker", ["tickets", "images", "spec"])
def test_init_writes_nothing_when_a_folder_it_needs_is_a_file(tmp_path, capsys, blocker):
    (tmp_path / blocker).write_text("mine\n")
    assert cli.main(["init", str(tmp_path)]) == 2
    assert [p.name for p in tmp_path.rglob("*")] == [blocker] and (tmp_path / blocker).read_text() == "mine\n"
    assert capsys.readouterr().err.strip() != ""


def test_init_writes_nothing_when_the_target_is_a_file(tmp_path, capsys):
    target = tmp_path / "target"
    target.write_text("mine\n")
    assert cli.main(["init", str(target)]) == 2
    assert list(tmp_path.iterdir()) == [target] and target.read_text() == "mine\n"
    assert "not a folder" in capsys.readouterr().err


def test_init_does_not_follow_a_symbolic_link_out_of_the_target(tmp_path, capsys):
    outside, target = tmp_path / "outside", tmp_path / "target"
    outside.mkdir()
    target.mkdir()
    (target / "images").symlink_to(outside)
    assert cli.main(["init", str(target)]) == 2
    assert list(outside.iterdir()) == [] and sorted(p.name for p in target.iterdir()) == ["images"]
    assert "symbolic link" in capsys.readouterr().err


def test_init_refuses_a_target_that_is_a_symbolic_link(tmp_path, capsys):
    real, link = tmp_path / "real", tmp_path / "link"
    real.mkdir()
    link.symlink_to(real)
    assert cli.main(["init", str(link)]) == 2
    assert list(real.iterdir()) == [] and "symbolic link" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["yes", "on", "null", "123", "1.5", "0x1F", "~", "True"])
def test_init_refuses_a_lane_name_that_yaml_reads_as_something_else(tmp_path, capsys, name):
    assert cli.main(["init", str(tmp_path / "new"), "--lane", name]) == 2
    assert not (tmp_path / "new").exists()
    assert f"a lane's name must read as text in YAML: {name} does not" in capsys.readouterr().err


def test_init_writes_a_lane_file_with_exactly_the_lane_asked_for(tmp_path):
    from airlock_engine import lanes
    assert cli.main(["init", str(tmp_path / "new"), "--lane", "thing-2"]) == 0
    assert list(lanes.load(tmp_path / "new" / "lanes.yaml").lanes) == ["thing-2"]
