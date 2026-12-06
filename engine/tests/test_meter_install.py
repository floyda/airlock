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
    ran: list[list[str]] = []
    held = install.Machine(gateway_config=tmp_path / "gateway.toml", agents=tmp_path / "LaunchAgents",
                           program=["/venv/bin/airlock", "meter", "serve"], run=lambda argv: ran.append(argv) or 0,
                           meter_up=lambda: True, gateway_up=lambda: True, wait_s=0.2)
    held.ran = ran
    return held


def test_the_block_registers_the_service_the_meter_actually_runs():
    assert f'name = "{service.MIDDLEWARE}"' in install.BLOCK and f'grpc_endpoint = "http://{service.GRPC}"' in install.BLOCK
    assert f"max_payload_bytes = {service.PAYLOAD}" in install.BLOCK and "allow_insecure_transport = true" in install.BLOCK
    assert install.BLOCK.startswith("# airlock-meter begin\n") and install.BLOCK.endswith("# airlock-meter end\n")


def test_install_starts_the_meter_first_then_registers_it_and_restarts_the_gateway(machine, tmp_path):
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
