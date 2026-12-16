import json
import plistlib
import sys
import time

import pytest

from airlock_engine import cli
from airlock_engine.meter import install, service

ORIGINAL = '[openshell]\nversion = 2\n\n[openshell.gateway]\ncompute_driver = "vm"\n'


class Launchd:
    """launchctl as a Mac has it: a job is there from its bootstrap to its bootout, and `print` says so. A bootout
    may return while the job is still going down (`lingers` more prints see it), and a bootstrap then fails."""

    def __init__(self, ran: list, lingers: int = 0, refuse_bootstrap: bool = False, gateway=None) -> None:
        self.ran, self.lingers, self.refuse_bootstrap = ran, lingers, refuse_bootstrap
        self.loaded, self.going = False, 0
        self.gateway = gateway      # a Gateway, which writes its log as it restarts

    def __call__(self, argv: list[str]) -> int:
        self.ran.append(argv)
        if argv[:3] == ["brew", "services", "restart"] and self.gateway is not None:
            self.gateway.restart()
        if argv[:2] == ["launchctl", "bootstrap"]:
            if self.refuse_bootstrap or self.loaded or self.going:
                return 5                                    # "Bootstrap failed: 5: Input/output error"
            self.loaded = True
        elif argv[:2] == ["launchctl", "bootout"]:
            if not self.loaded:
                return 3
            self.loaded, self.going = False, self.lingers
        elif argv[:2] == ["launchctl", "print"]:
            if self.going:
                self.going -= 1
                return 0
            return 0 if self.loaded else 113
        return 0


class Gateway:
    """OpenShell's gateway as its log tells it: at each start, a line naming the files it loaded, then a line for
    each middleware registered in them."""

    def __init__(self, log, loads) -> None:
        self.log, self.loads = log, loads

    def restart(self) -> None:
        lines = [f'INFO openshell_server: Gateway configuration loaded from base file and drop-in configs '
                 f'files=["{self.loads}"]']
        if 'name = "airlock-meter"' in self.loads.read_text():
            lines.append('INFO openshell_server: supervisor middleware registered name="airlock-meter"')
        with open(self.log, "a") as out:
            out.write("\n".join(lines) + "\n")


@pytest.fixture
def machine(tmp_path, monkeypatch):
    monkeypatch.setenv("AIRLOCK_STATE", str(tmp_path / "state"))
    (tmp_path / "gateway.toml").write_text(ORIGINAL)
    (tmp_path / "checkout" / ".git").mkdir(parents=True)
    ran: list[list[str]] = []
    gateway = Gateway(tmp_path / "gateway.out.log", tmp_path / "gateway.toml")
    held = install.Machine(gateway_config=tmp_path / "gateway.toml", agents=tmp_path / "LaunchAgents",
                           gateway_logs=(tmp_path / "gateway.out.log",), gateway_candidates=(tmp_path / "gateway.toml",),
                           program=["/venv/bin/airlock", "meter", "serve"], run=Launchd(ran, gateway=gateway),
                           meter_up=lambda: True, gateway_up=lambda: True, wait_s=0.2, checkout=tmp_path / "checkout",
                           ports_free=lambda: True, meter_started=lambda: time.time(), can_load=lambda program: None)
    held.ran, held.gateway = ran, gateway
    return held


def test_the_block_registers_the_service_the_meter_actually_runs():
    assert f'name = "{service.MIDDLEWARE}"' in install.BLOCK and f'grpc_endpoint = "http://{service.GRPC}"' in install.BLOCK
    assert f"max_payload_bytes = {service.PAYLOAD}" in install.BLOCK and "allow_insecure_transport = true" in install.BLOCK
    assert install.BLOCK.startswith("# airlock-meter begin\n") and install.BLOCK.endswith("# airlock-meter end\n")


def test_install_starts_the_meter_first_then_registers_it_and_restarts_the_gateway(machine, tmp_path):
    def answers():
        assert (tmp_path / "gateway.toml").read_text() == ORIGINAL     # not touched until the meter answers
        return True
    machine.meter_up = answers
    install.install(machine, daily=None)
    job = plistlib.loads((tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").read_bytes())
    assert job["Label"] == "dev.airlock.meter" and job["RunAtLoad"] is True and job["KeepAlive"] is True
    assert job["ProgramArguments"][:3] == ["/venv/bin/airlock", "meter", "serve"]
    config = (tmp_path / "gateway.toml").read_text()
    assert config == ORIGINAL + "\n" + install.BLOCK
    assert (tmp_path / "gateway.toml.before-airlock-meter").read_text() == ORIGINAL
    did = [" ".join(argv[:3]) for argv in machine.ran]
    assert did.index("launchctl bootstrap gui/%d" % install.UID) < did.index("brew services restart")


def test_installing_twice_changes_nothing_more_and_uninstall_puts_the_config_back_byte_for_byte(machine, tmp_path):
    install.install(machine, daily=None)
    install.install(machine, daily=None)
    assert (tmp_path / "gateway.toml").read_text().count("airlock-meter begin") == 1
    assert (tmp_path / "gateway.toml.before-airlock-meter").read_text() == ORIGINAL
    install.uninstall(machine)
    assert (tmp_path / "gateway.toml").read_text() == ORIGINAL
    assert not (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").exists()
    did = [" ".join(argv[:2]) for argv in machine.ran]
    assert did[-2:] == ["brew services", "launchctl bootout"]          # the gateway lets go of the meter first


def test_uninstall_keeps_a_copy_of_the_config_it_rewrites_named_by_the_time(machine, tmp_path):
    install.install(machine, daily=None)
    registered = (tmp_path / "gateway.toml").read_text()
    install.uninstall(machine)
    copies = sorted(tmp_path.glob("gateway.toml.before-uninstall-*"))
    assert [p.read_text() for p in copies] == [registered]
    install.uninstall(machine)                                          # nothing registered: nothing rewritten, no copy
    assert sorted(tmp_path.glob("gateway.toml.before-uninstall-*")) == copies
    assert "before-uninstall-" in "\n".join(install.unplan(machine))


def test_a_meter_that_does_not_come_up_leaves_the_gateway_config_untouched(machine, tmp_path):
    machine.meter_up = lambda: False
    with pytest.raises(install.InstallError, match="did not start"):
        install.install(machine, daily=None)
    assert (tmp_path / "gateway.toml").read_text() == ORIGINAL
    assert not (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").exists()


def test_a_gateway_that_does_not_come_back_gets_its_old_config_and_another_restart(machine, tmp_path):
    answers = iter([False] * 1000)
    machine.gateway_up = lambda: next(answers)
    with pytest.raises(install.InstallError, match="gateway did not come back"):
        install.install(machine, daily=None)
    assert (tmp_path / "gateway.toml").read_text() == ORIGINAL
    assert [argv[:3] for argv in machine.ran].count(["brew", "services", "restart"]) == 2
    assert not (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").exists()    # the service this run added is gone
    assert ["launchctl", "bootout"] in [argv[:2] for argv in machine.ran[-3:]] and not machine.run.loaded


def test_a_config_someone_edited_between_the_markers_is_not_guessed_at(machine, tmp_path):
    (tmp_path / "gateway.toml").write_text(ORIGINAL + "# airlock-meter begin\nname = \"something else\"\n")
    with pytest.raises(install.InstallError, match="by hand"):
        install.install(machine, daily=None)
    with pytest.raises(install.InstallError, match="by hand"):
        install.uninstall(machine)


def test_the_plan_names_every_file_and_command_before_anything_is_done(machine, tmp_path):
    lines = "\n".join(install.plan(machine, daily=40.0))
    for expected in ("dev.airlock.meter.plist", "gateway.toml", "gateway.toml.before-airlock-meter",
                     "brew services restart openshell", "$40.00", "will not start"):
        assert expected in lines
    assert machine.ran == [] and (tmp_path / "gateway.toml").read_text() == ORIGINAL
    assert "meter.db" in "\n".join(install.unplan(machine))            # says the books are kept


def test_the_plan_counts_the_lines_the_install_really_adds(machine, tmp_path):
    install.install(machine, daily=None)
    added = (tmp_path / "gateway.toml").read_text().count("\n") - ORIGINAL.count("\n")
    assert f"add {added} lines" in "\n".join(install.plan(machine, daily=None))


def test_no_gateway_config_is_an_error_before_anything_is_touched(machine, tmp_path):
    (tmp_path / "gateway.toml").unlink()
    with pytest.raises(install.InstallError, match="no gateway config"):
        install.install(machine, daily=None)
    assert machine.ran == []


@pytest.mark.parametrize("command", ["install", "uninstall"])
def test_answering_no_to_the_question_changes_nothing(machine, tmp_path, monkeypatch, capsys, command):
    monkeypatch.setattr(install, "Machine", lambda: machine)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert cli.main(["meter", command]) == 2
    seen = capsys.readouterr()
    assert f"airlock meter {command} will:" in seen.out and "nothing was changed" in seen.err
    assert machine.ran == [] and (tmp_path / "gateway.toml").read_text() == ORIGINAL
    assert not (tmp_path / "LaunchAgents").exists() and not list(tmp_path.glob("gateway.toml.before-*"))


def test_yes_goes_ahead_without_asking(machine, tmp_path, monkeypatch):
    monkeypatch.setattr(install, "Machine", lambda: machine)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("asked"))
    assert cli.main(["meter", "install", "--yes"]) == 0
    assert install.BLOCK in (tmp_path / "gateway.toml").read_text()
    assert cli.main(["meter", "uninstall", "--yes"]) == 0
    assert (tmp_path / "gateway.toml").read_text() == ORIGINAL


def test_a_daily_limit_given_to_install_is_written_to_the_meters_books(machine, tmp_path):
    install.install(machine, daily=40.0)
    assert json.loads((tmp_path / "state" / "meter.json").read_text()) == {"daily_usd": 40.0}


def _fresh(machine, tmp_path, **changes):
    for name, value in changes.items():
        setattr(machine, name, value)
    machine.ran.clear()
    return machine


def test_uninstall_sees_the_gateway_back_before_it_stops_the_meter(machine, tmp_path):
    install.install(machine, daily=None)
    machine.ran.clear()

    def back():
        assert not any(argv[:2] == ["launchctl", "bootout"] for argv in machine.ran)    # the meter still runs
        assert (tmp_path / "gateway.toml").read_text() == ORIGINAL
        return True
    machine.gateway_up = back
    install.uninstall(machine)
    assert machine.ran[0][:3] == ["brew", "services", "restart"] and machine.ran[-1][:2] == ["launchctl", "bootout"]


def test_an_uninstall_whose_gateway_does_not_come_back_puts_the_registration_back_and_keeps_the_meter(machine, tmp_path):
    install.install(machine, daily=None)
    registered = (tmp_path / "gateway.toml").read_text()
    machine.ran.clear()
    machine.gateway_up = lambda: False
    with pytest.raises(install.InstallError, match="did not come back"):
        install.uninstall(machine)
    assert (tmp_path / "gateway.toml").read_text() == registered
    assert (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").exists()
    assert not any(argv[:2] == ["launchctl", "bootout"] for argv in machine.ran)


def test_a_reinstall_that_cannot_start_the_new_meter_puts_the_old_service_back(machine, tmp_path):
    install.install(machine, daily=None)
    plist = tmp_path / "LaunchAgents" / "dev.airlock.meter.plist"
    old, registered = plist.read_bytes(), (tmp_path / "gateway.toml").read_text()
    # The new program never answers; the old one does, once it is started again.
    _fresh(machine, tmp_path, program=["/elsewhere/airlock", "meter", "serve"],
           meter_up=lambda: b"/venv/bin/airlock" in plist.read_bytes())
    with pytest.raises(install.InstallError, match="did not start") as caught:
        install.install(machine, daily=None)
    assert plist.read_bytes() == old and (tmp_path / "gateway.toml").read_text() == registered
    assert machine.ran[-1][:2] == ["launchctl", "bootstrap"]        # the old one was started again
    assert "put back: the login service" in str(caught.value) and "NOT put back" not in str(caught.value)


def test_a_reinstall_over_a_healthy_install_restarts_the_service_and_leaves_the_gateway_alone(machine, tmp_path):
    """Found on the real machine: an install over a working one changed nothing, and the old code kept running.
    Install always ends with the service running the code now on disk; a gateway already set up is not touched."""
    install.install(machine, daily=None)
    assert machine.run.loaded
    _fresh(machine, tmp_path)
    install.install(machine, daily=25.0)
    did = [argv[:2] for argv in machine.ran]
    assert ["launchctl", "bootout"] in did and did.index(["launchctl", "bootout"]) < did.index(["launchctl", "bootstrap"])
    assert machine.run.loaded and ["brew", "services"] not in did
    assert json.loads((tmp_path / "state" / "meter.json").read_text()) == {"daily_usd": 25.0}
    assert "restart the meter's login service" in "\n".join(install.plan(machine, None))


def test_an_install_that_finds_an_older_meter_still_answering_is_a_failure(machine, tmp_path):
    """The meter that answers must have started after the install began, or the old code is still running."""
    install.install(machine, daily=None)
    _fresh(machine, tmp_path, meter_started=lambda: time.time() - 3600)
    with pytest.raises(install.InstallError, match="started before this install"):
        install.install(machine, daily=None)


def test_a_registration_with_no_service_file_is_not_repaired_by_guessing(machine, tmp_path):
    install.install(machine, daily=None)
    (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").unlink()
    _fresh(machine, tmp_path)
    with pytest.raises(install.InstallError, match="uninstall"):
        install.install(machine, daily=None)
    assert machine.ran == []


def test_a_command_that_fails_is_a_failure_and_everything_is_put_back(machine, tmp_path):
    machine.run = Launchd(machine.ran, refuse_bootstrap=True)
    with pytest.raises(install.InstallError, match="would not start"):
        install.install(machine, daily=None)
    assert not (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").exists()
    assert (tmp_path / "gateway.toml").read_text() == ORIGINAL


def test_a_failed_brew_restart_rolls_the_config_back(machine, tmp_path):
    launchd = Launchd([], gateway=machine.gateway)
    machine.run = lambda argv: machine.ran.append(argv) or (1 if argv[:3] == ["brew", "services", "restart"] and
                                                              "airlock-meter" in (tmp_path / "gateway.toml").read_text()
                                                              else launchd(argv))
    with pytest.raises(install.InstallError, match="brew services restart"):
        install.install(machine, daily=None)
    assert (tmp_path / "gateway.toml").read_text() == ORIGINAL
    assert not (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").exists()


def test_any_exception_runs_the_rollback_and_each_step_is_tried_even_when_one_fails(machine, tmp_path, monkeypatch):
    real = install._replace

    def failing(path, data):
        if path == machine.gateway_config and data != ORIGINAL.encode():
            raise PermissionError("read-only")
        return real(path, data)
    monkeypatch.setattr(install, "_replace", failing)
    with pytest.raises(install.InstallError, match="PermissionError") as caught:
        install.install(machine, daily=40.0)
    assert not (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").exists()
    assert not (tmp_path / "state" / "meter.json").exists()            # the limit this run set is gone too
    assert "put back" in str(caught.value)
    # a step that cannot be undone is listed with its command, and the others still run
    monkeypatch.setattr(install, "_replace", lambda path, data: (_ for _ in ()).throw(OSError("disk")) if path == machine.gateway_config else real(path, data))
    with pytest.raises(install.InstallError, match="NOT put back") as caught:
        install.install(machine, daily=40.0)
    assert f"cp {machine.backup} {machine.gateway_config}" in str(caught.value)
    assert not (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").exists()


def test_the_gateways_config_is_written_through_a_temporary_file_and_keeps_its_mode(machine, tmp_path, monkeypatch):
    (tmp_path / "gateway.toml").chmod(0o640)
    seen = []
    real = install.os.replace
    monkeypatch.setattr(install.os, "replace", lambda a, b: (seen.append((a.name, b.name)), real(a, b))[1])
    install.install(machine, daily=None)
    assert any(name == "gateway.toml" and temp.startswith(".gateway.toml.") for temp, name in seen)
    assert (tmp_path / "gateway.toml").stat().st_mode & 0o777 == 0o640
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".gateway.toml.")]


@pytest.mark.parametrize("bad", ["nan", "inf", "-1", "soon", "nonee"])
def test_a_daily_limit_that_cannot_be_kept_is_refused_before_anything_is_changed(machine, tmp_path, monkeypatch, capsys, bad):
    monkeypatch.setattr(install, "Machine", lambda: machine)
    assert cli.main(["meter", "install", "--yes", "--daily", bad]) == 2
    assert machine.ran == [] and not (tmp_path / "LaunchAgents").exists()
    with pytest.raises(install.InstallError, match="--daily"):
        install.install(machine, daily=bad)
    assert machine.ran == []


def test_a_limit_of_none_takes_the_limit_off(machine, tmp_path):
    install.install(machine, daily=10.0)
    install.install(machine, daily="none")
    assert json.loads((tmp_path / "state" / "meter.json").read_text()) == {"daily_usd": None}


@pytest.mark.parametrize("original", [ORIGINAL, ORIGINAL.rstrip("\n"), ORIGINAL + "\n\n"])
def test_uninstall_gives_back_the_original_bytes_with_or_without_a_final_newline(machine, tmp_path, original):
    (tmp_path / "gateway.toml").write_text(original)
    install.install(machine, daily=None)
    install.uninstall(machine)
    assert (tmp_path / "gateway.toml").read_bytes() == original.encode()


def test_a_linked_worktree_is_refused_unless_asked_for_and_the_plan_then_warns(machine, tmp_path):
    (tmp_path / "checkout" / ".git").rmdir()
    (tmp_path / "checkout" / ".git").write_text("gitdir: /somewhere/.git/worktrees/x\n")
    with pytest.raises(install.InstallError, match="--from-worktree"):
        install.install(machine, daily=None)
    assert machine.ran == []
    assert "WARNING" in "\n".join(install.plan(machine, None, from_worktree=True))
    assert "stops working" in "\n".join(install.plan(machine, None, from_worktree=True))
    install.install(machine, daily=None, from_worktree=True)
    assert install.BLOCK in (tmp_path / "gateway.toml").read_text()


def test_the_plan_prints_the_program_and_its_checkout_and_a_normal_checkout_has_no_warning(machine, tmp_path):
    lines = "\n".join(install.plan(machine, None))
    assert "/venv/bin/airlock meter serve" in lines and str(tmp_path / "checkout") in lines and "WARNING" not in lines


def test_a_service_whose_program_is_gone_is_said_so_by_status_and_the_uninstall_plan(machine, tmp_path, monkeypatch, capsys):
    install.install(machine, daily=None)                                # /venv/bin/airlock is not there
    assert "not there any more" in install.stale_program(machine)
    assert "not there any more" in "\n".join(install.unplan(machine))
    monkeypatch.setattr(install, "Machine", lambda: machine)
    monkeypatch.setattr("airlock_engine.meter.client.status", lambda: {"day": "2026-12-06", "runs": {}})
    assert cli.main(["meter", "status"]) == 0
    assert "not there any more" in capsys.readouterr().out
    machine.program = [sys.executable]
    install.install(machine, daily=None)
    assert install.stale_program(machine) is None


def test_the_service_is_told_which_state_folder_to_use(machine, tmp_path):
    install.install(machine, daily=None)
    job = plistlib.loads((tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").read_bytes())
    assert job["ProgramArguments"][-2:] == ["--state", str(tmp_path / "state")]


def _stopped_before_started(ran: list[list[str]]) -> None:
    """Each bootstrap after a bootout comes only once a print has said the old job is gone."""
    for at, argv in enumerate(ran):
        if argv[:2] == ["launchctl", "bootstrap"]:
            before = ran[:at]
            if ["launchctl", "bootout"] in [each[:2] for each in before]:
                last_out = max(i for i, each in enumerate(before) if each[:2] == ["launchctl", "bootout"])
                prints = [each for each in before[last_out:] if each[:2] == ["launchctl", "print"]]
                assert prints, "bootstrap with no look at whether the old job had gone"


def test_a_reinstall_waits_for_the_old_service_to_go_before_starting_the_new_one(machine, tmp_path):
    """Review I8: a bootout returns while the job is still going down, and a bootstrap then fails."""
    install.install(machine, daily=None)
    _fresh(machine, tmp_path, program=["/elsewhere/airlock", "meter", "serve"], run=Launchd(machine.ran, lingers=2, gateway=machine.gateway))
    machine.run.loaded = True
    install.install(machine, daily=None)
    assert machine.run.loaded
    _stopped_before_started(machine.ran)


def test_a_rollback_waits_for_the_new_service_to_go_before_starting_the_old_one_again(machine, tmp_path):
    install.install(machine, daily=None)
    plist = tmp_path / "LaunchAgents" / "dev.airlock.meter.plist"
    old = plist.read_bytes()
    _fresh(machine, tmp_path, program=["/elsewhere/airlock", "meter", "serve"], meter_up=lambda: b"/venv/bin/airlock" in plist.read_bytes(),
           run=Launchd(machine.ran, lingers=2, gateway=machine.gateway))
    machine.run.loaded = True
    with pytest.raises(install.InstallError, match="did not start") as caught:
        install.install(machine, daily=None)
    assert "NOT put back" not in str(caught.value) and plist.read_bytes() == old and machine.run.loaded
    _stopped_before_started(machine.ran)


def test_a_reinstall_waits_for_the_meters_ports_to_be_free(machine, tmp_path):
    install.install(machine, daily=None)
    busy = iter([False, False, True])
    seen = []

    def ports_free():
        seen.append(len(machine.ran))
        return next(busy, True)
    _fresh(machine, tmp_path, program=["/elsewhere/airlock", "meter", "serve"], ports_free=ports_free)
    machine.run.loaded = True
    install.install(machine, daily=None)
    started = [i for i, argv in enumerate(machine.ran) if argv[:2] == ["launchctl", "bootstrap"]]
    assert len(seen) >= 3 and started[0] >= seen[2]


def test_an_old_service_that_will_not_go_is_a_failure_before_anything_is_started(machine, tmp_path):
    install.install(machine, daily=None)
    _fresh(machine, tmp_path, program=["/elsewhere/airlock", "meter", "serve"], ports_free=lambda: False)
    machine.run.loaded = True
    with pytest.raises(install.InstallError, match="did not stop"):
        install.install(machine, daily=None)


def test_the_ports_waited_on_are_the_ones_the_meter_listens_on():
    assert install.PORTS == tuple(int(address.rpartition(":")[2]) for address in (service.GRPC, service.CONTROL))


@pytest.mark.parametrize("given, expected", [("0", 0.0), ("none", "none"), ("None", "none"), ("NONE", "none"),
                                             (" none ", "none"), ("12.5", 12.5)])
def test_install_and_limit_read_a_daily_limit_alike(machine, tmp_path, monkeypatch, given, expected):
    """Review Minor 4: 0 is a limit, that refuses everything; `none`, in any case, takes the limit off."""
    assert install.parse_daily(given) == expected
    assert cli.main(["meter", "limit", "--daily", given]) == 0
    written = json.loads((tmp_path / "state" / "meter.json").read_text())["daily_usd"]
    assert written == (None if expected == "none" else expected)


def test_the_help_says_what_a_daily_limit_of_0_does(capsys):
    for command in ("limit", "install"):
        with pytest.raises(SystemExit):
            cli.main(["meter", command, "--help"])
        assert "0 refuses every call" in " ".join(capsys.readouterr().out.split())


def test_a_service_whose_interpreter_cannot_load_the_meter_is_said_so(machine, tmp_path):
    """Review Minor 9: a checkout switched to a commit without the meter, or an environment without grpcio."""
    broken = tmp_path / "python3"
    broken.write_text("#!/bin/sh\necho \"ModuleNotFoundError: No module named 'grpc'\" >&2\nexit 1\n")
    broken.chmod(0o755)
    machine.program = [str(broken)]
    install.install(machine, daily=None)
    said = install.stale_program(machine)
    assert "cannot load the meter" in said and "No module named 'grpc'" in said
    assert said in "\n".join(install.unplan(machine))
    assert "cannot load the meter" in "\n".join(install.plan(machine, None))
    machine.program = [sys.executable]
    install.install(machine, daily=None)
    assert install.stale_program(machine) is None and "cannot load" not in "\n".join(install.plan(machine, None))


def test_an_interpreter_that_hangs_is_given_up_on_in_bounded_time(machine, tmp_path, monkeypatch):
    slow = tmp_path / "python3"
    slow.write_text("#!/bin/sh\nsleep 30\n")
    slow.chmod(0o755)
    monkeypatch.setattr(install, "PROBE_S", 0.5)
    machine.program = [str(slow)]
    install.install(machine, daily=None)
    assert "did not load the meter within" in install.stale_program(machine)


def _status_with(monkeypatch, machine, started, code):
    monkeypatch.setattr(install, "Machine", lambda: machine)
    monkeypatch.setattr("airlock_engine.meter.client.status",
                        lambda: {"day": "2026-12-07", "runs": {}, "started": started, "code": str(code)})


def test_status_says_when_the_meters_code_changed_after_it_started(machine, tmp_path, monkeypatch, capsys):
    code = tmp_path / "airlock_engine"
    (code / "meter").mkdir(parents=True)
    (code / "meter" / "service.py").write_text("# new\n")
    _status_with(monkeypatch, machine, time.time() - 3600, code)
    assert cli.main(["meter", "status"]) == 0
    out = capsys.readouterr().out
    assert "started " in out and "changed since the meter started" in out and "airlock meter install" in out
    _status_with(monkeypatch, machine, time.time() + 5, code)
    assert cli.main(["meter", "status"]) == 0
    out = capsys.readouterr().out
    assert "started " in out and "changed since" not in out


def _broken_interpreter(tmp_path):
    broken = tmp_path / "python3-broken"
    broken.write_text("#!/bin/sh\necho \"ModuleNotFoundError: No module named 'grpc'\" >&2\nexit 1\n")
    broken.chmod(0o755)
    return broken


def test_an_install_whose_code_cannot_load_refuses_before_it_stops_the_working_meter(machine, tmp_path):
    """R1: the common reason to install again is new code; if it cannot load, the meter running the old code from
    memory must not be stopped. Nothing is changed, and the reason is said."""
    install.install(machine, daily=None)
    plist = tmp_path / "LaunchAgents" / "dev.airlock.meter.plist"
    old, registered = plist.read_bytes(), (tmp_path / "gateway.toml").read_text()
    _fresh(machine, tmp_path, program=[str(_broken_interpreter(tmp_path)), "-m", "airlock_engine.cli", "meter", "serve"],
           can_load=install._cannot_load)
    with pytest.raises(install.InstallError, match="No module named 'grpc'") as caught:
        install.install(machine, daily=25.0)
    assert "nothing was changed" in str(caught.value)
    assert machine.ran == [] and machine.run.loaded                     # no bootout: the old meter still runs
    assert plist.read_bytes() == old and (tmp_path / "gateway.toml").read_text() == registered
    assert not (tmp_path / "state" / "meter.json").exists()


def test_a_rollback_whose_old_meter_does_not_answer_says_so_and_what_to_do(machine, tmp_path):
    """Minor 1 and 2: the rollback sees the old meter answer before it says "put back"; when it does not, it says so,
    and the line for the owner starts the service, it does not delete it."""
    install.install(machine, daily=None)
    plist = tmp_path / "LaunchAgents" / "dev.airlock.meter.plist"
    _fresh(machine, tmp_path, meter_up=lambda: False)                   # the same program: the old one fails too
    with pytest.raises(install.InstallError, match="did not start") as caught:
        install.install(machine, daily=None)
    said = str(caught.value)
    assert "NOT put back" in said and "not answering" in said
    assert f"launchctl bootstrap gui/{install.UID} {plist}" in said and "airlock meter status" in said
    assert "will not start without" in said and f"rm {plist}" not in said
    assert plist.exists()


def _started(log, *files):
    with open(log, "a") as out:
        out.write("INFO Gateway configuration loaded from base file and drop-in configs files=["
                  + ", ".join(f'"{each}"' for each in files) + "]\n")


def test_the_config_is_the_one_the_gateways_log_says_it_loaded_not_homebrews(machine, tmp_path):
    user = tmp_path / "home" / "gateway.toml"
    user.parent.mkdir()
    user.write_text(ORIGINAL)
    machine.gateway_candidates = (tmp_path / "gateway.toml",)          # only Homebrew's is where airlock looks
    _started(tmp_path / "gateway.out.log", user, tmp_path / "home" / "gateway.d" / "10-extra.toml")
    install.locate(machine)
    assert machine.gateway_config == user and "log says" in machine.found_by
    assert str(user) in "\n".join(install.plan(machine, None))
    machine.gateway.loads = user
    install.install(machine, daily=None)
    assert install.BLOCK in user.read_text() and (tmp_path / "gateway.toml").read_text() == ORIGINAL


def test_a_tilde_in_the_logs_file_list_is_the_home_folder(machine, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home" / ".config" / "openshell").mkdir(parents=True)
    (tmp_path / "home" / ".config" / "openshell" / "gateway.toml").write_text(ORIGINAL)
    _started(tmp_path / "gateway.out.log", "~/.config/openshell/gateway.toml")
    assert install.locate(machine).gateway_config == tmp_path / "home" / ".config" / "openshell" / "gateway.toml"


def test_the_last_start_in_the_log_is_believed(machine, tmp_path):
    other = tmp_path / "other.toml"
    other.write_text(ORIGINAL)
    _started(tmp_path / "gateway.out.log", other)
    _started(tmp_path / "gateway.out.log", tmp_path / "gateway.toml")
    assert install.locate(machine).gateway_config == tmp_path / "gateway.toml"


def test_without_a_word_in_the_log_the_first_config_where_openshell_looks_is_taken(machine, tmp_path):
    user = tmp_path / "user.toml"
    machine.gateway_candidates = (user, tmp_path / "gateway.toml")
    assert install.locate(machine).gateway_config == tmp_path / "gateway.toml"     # the user's is not there
    user.write_text(ORIGINAL)
    assert install.locate(machine).gateway_config == user                          # there, it comes first
    assert "does not say" in machine.found_by


def test_when_it_cannot_tell_which_config_the_gateway_loads_it_asks_for_gateway_config(machine, tmp_path):
    machine.gateway_candidates = (tmp_path / "none.toml",)
    with pytest.raises(install.InstallError, match="--gateway-config PATH"):
        install.locate(machine)


def test_a_config_named_with_gateway_config_is_used_and_one_that_is_not_there_is_refused(machine, tmp_path):
    named = tmp_path / "named.toml"
    with pytest.raises(install.InstallError, match="not a file"):
        install.locate(machine, named)
    named.write_text(ORIGINAL)
    _started(tmp_path / "gateway.out.log", tmp_path / "gateway.toml")
    assert install.locate(machine, named).gateway_config == named


def test_an_install_the_gateway_did_not_load_is_undone(machine, tmp_path):
    machine.gateway.loads = tmp_path / "elsewhere.toml"                # the gateway really reads another file
    machine.gateway.loads.write_text(ORIGINAL)
    with pytest.raises(install.InstallError, match="not .*gateway.toml.*--gateway-config") as caught:
        install.install(machine, daily=None)
    assert "put back" in str(caught.value)
    assert (tmp_path / "gateway.toml").read_text() == ORIGINAL
    assert not (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").exists() and not machine.run.loaded
    assert [argv[:3] for argv in machine.ran].count(["brew", "services", "restart"]) == 2


def test_an_install_whose_registration_is_not_in_the_gateways_log_is_undone(machine, tmp_path):
    machine.gateway.restart = lambda: _started(tmp_path / "gateway.out.log", tmp_path / "gateway.toml")
    with pytest.raises(install.InstallError, match="does not show the airlock-meter registration"):
        install.install(machine, daily=None)
    assert (tmp_path / "gateway.toml").read_text() == ORIGINAL
    assert not (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").exists()


def test_an_install_with_no_gateway_log_at_all_is_undone(machine, tmp_path):
    machine.gateway.restart = lambda: None
    with pytest.raises(install.InstallError, match="no start-up line"):
        install.install(machine, daily=None)
    assert (tmp_path / "gateway.toml").read_text() == ORIGINAL


def test_a_registration_seen_in_the_log_before_this_restart_does_not_count(machine, tmp_path):
    machine.gateway.restart()                                          # an old start, with the meter's name in it
    (tmp_path / "gateway.out.log").write_text('x files=["' + str(tmp_path / "gateway.toml") + '"]\nairlock-meter\n')
    machine.gateway.restart = lambda: _started(tmp_path / "gateway.out.log", tmp_path / "gateway.toml")
    with pytest.raises(install.InstallError, match="registration"):
        install.install(machine, daily=None)


def test_uninstall_also_takes_the_block_out_of_a_config_the_gateway_does_not_load(machine, tmp_path):
    install.install(machine, daily=None)
    stale = tmp_path / "homebrew.toml"
    stale.write_text(ORIGINAL + "\n" + install.BLOCK)
    machine.gateway_candidates = (tmp_path / "gateway.toml", stale)
    install.locate(machine)
    assert machine.other_configs == (stale,)
    assert str(stale) in "\n".join(install.unplan(machine)) and str(stale) in "\n".join(install.plan(machine, None))
    install.uninstall(machine)
    assert stale.read_text() == ORIGINAL and (tmp_path / "gateway.toml").read_text() == ORIGINAL
    assert [p.read_text() for p in tmp_path.glob("homebrew.toml.before-uninstall-*")] == [ORIGINAL + "\n" + install.BLOCK]


def test_a_meter_registered_by_hand_without_the_markers_is_not_added_twice(machine, tmp_path):
    (tmp_path / "gateway.toml").write_text(ORIGINAL + '\n[[openshell.supervisor.middleware]]\nname = "airlock-meter"\n')
    with pytest.raises(install.InstallError, match="without airlock's markers"):
        install.install(machine, daily=None)
    assert machine.ran == []


def test_meter_install_takes_gateway_config_from_the_command_line(machine, tmp_path, monkeypatch, capsys):
    named = tmp_path / "named.toml"
    named.write_text(ORIGINAL)
    machine.gateway.loads = named
    monkeypatch.setattr(install, "Machine", lambda: machine)
    assert cli.main(["meter", "install", "--yes", "--gateway-config", str(named)]) == 0
    assert install.BLOCK in named.read_text() and (tmp_path / "gateway.toml").read_text() == ORIGINAL
    assert "named with --gateway-config" in capsys.readouterr().out
    assert cli.main(["meter", "uninstall", "--yes", "--gateway-config", str(named)]) == 0
    assert named.read_text() == ORIGINAL
