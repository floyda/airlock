import json
import plistlib

import pytest

from airlock_engine import cli
from airlock_engine.meter import install, service

ORIGINAL = '[openshell]\nversion = 2\n\n[openshell.gateway]\ncompute_driver = "vm"\n'


@pytest.fixture
def machine(tmp_path, monkeypatch):
    monkeypatch.setenv("AIRLOCK_STATE", str(tmp_path / "state"))
    (tmp_path / "gateway.toml").write_text(ORIGINAL)
    (tmp_path / "checkout" / ".git").mkdir(parents=True)
    ran: list[list[str]] = []
    held = install.Machine(gateway_config=tmp_path / "gateway.toml", agents=tmp_path / "LaunchAgents",
                           program=["/venv/bin/airlock", "meter", "serve"], run=lambda argv: ran.append(argv) or 0,
                           meter_up=lambda: True, gateway_up=lambda: True, wait_s=0.2, checkout=tmp_path / "checkout")
    held.ran = ran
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
    assert ["launchctl", "bootout"] == machine.ran[-1][:2]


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
    _fresh(machine, tmp_path, program=["/elsewhere/airlock", "meter", "serve"], meter_up=lambda: False)
    with pytest.raises(install.InstallError, match="did not start"):
        install.install(machine, daily=None)
    assert plist.read_bytes() == old and (tmp_path / "gateway.toml").read_text() == registered
    assert machine.ran[-1][:2] == ["launchctl", "bootstrap"]        # the old one was started again


def test_a_reinstall_over_a_healthy_install_changes_only_the_daily_limit(machine, tmp_path):
    install.install(machine, daily=None)
    _fresh(machine, tmp_path)
    install.install(machine, daily=25.0)
    assert machine.ran == []
    assert json.loads((tmp_path / "state" / "meter.json").read_text()) == {"daily_usd": 25.0}


def test_a_registration_with_no_service_file_is_not_repaired_by_guessing(machine, tmp_path):
    install.install(machine, daily=None)
    (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").unlink()
    _fresh(machine, tmp_path)
    with pytest.raises(install.InstallError, match="uninstall"):
        install.install(machine, daily=None)
    assert machine.ran == []


def test_a_command_that_fails_is_a_failure_and_everything_is_put_back(machine, tmp_path):
    def run(argv):
        machine.ran.append(argv)
        return 1 if argv[:2] == ["launchctl", "bootstrap"] else 0
    machine.run = run
    with pytest.raises(install.InstallError, match="would not start"):
        install.install(machine, daily=None)
    assert not (tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").exists()
    assert (tmp_path / "gateway.toml").read_text() == ORIGINAL


def test_a_failed_brew_restart_rolls_the_config_back(machine, tmp_path):
    machine.run = lambda argv: machine.ran.append(argv) or (1 if argv[:3] == ["brew", "services", "restart"] and
                                                              "airlock-meter" in (tmp_path / "gateway.toml").read_text() else 0)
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


@pytest.mark.parametrize("bad", ["nan", "inf", "-1", "soon"])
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
    machine.program = [__file__]
    install.install(machine, daily=None)
    assert install.stale_program(machine) is None


def test_the_service_is_told_which_state_folder_to_use(machine, tmp_path):
    install.install(machine, daily=None)
    job = plistlib.loads((tmp_path / "LaunchAgents" / "dev.airlock.meter.plist").read_bytes())
    assert job["ProgramArguments"][-2:] == ["--state", str(tmp_path / "state")]
