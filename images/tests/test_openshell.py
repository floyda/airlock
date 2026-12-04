import subprocess
from pathlib import Path

import pytest

from airlock_sandbox import openshell
from airlock_sandbox.openshell import SandboxError, SandboxTimeout


class FakeOpenShell:
    """Stands in for subprocess.run: records calls and pretends created sandboxes are ready."""

    def __init__(self):
        self.calls: list[tuple[list[str], dict]] = []
        self.created: list[str] = []
        self.fail_on: str | None = None
        self.ready = True

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self.fail_on and self.fail_on in argv:
            return subprocess.CompletedProcess(argv, 1, b"", b"boom")
        if argv[1:3] == ["sandbox", "create"]:
            self.created.append(argv[argv.index("--name") + 1])
        if argv[1:3] == ["sandbox", "list"]:
            phase = "Ready" if self.ready else "Provisioning"
            lines = [f"{name}  2026-12-04 10:00:00  {phase}" for name in self.created]
            return subprocess.CompletedProcess(argv, 0, "\n".join(["NAME  CREATED  PHASE", *lines]).encode(), b"")
        return subprocess.CompletedProcess(argv, 0, b"out", b"")

    def commands(self):
        return [argv[2] for argv, _ in self.calls if argv[1] == "sandbox"]


@pytest.fixture
def fake(monkeypatch):
    fake = FakeOpenShell()
    monkeypatch.setattr(openshell.subprocess, "run", fake)
    monkeypatch.setattr(openshell.time, "sleep", lambda seconds: None)
    return fake


def open_sandbox(**extra):
    return openshell.sandbox("airlock-test", image="/img.tar", policy=Path("/p.yaml"), **extra)


def test_a_sandbox_is_created_detached_and_deleted_afterwards(fake):
    with open_sandbox() as name:
        assert name.startswith("airlock-test-")
    create = fake.calls[0][0]
    assert create[:3] == ["openshell", "sandbox", "create"]
    assert create[create.index("--from") + 1] == "/img.tar"
    assert create[create.index("--policy") + 1] == "/p.yaml"
    assert "--detach" in create and "--no-tty" in create
    assert create[-3:] == ["--", "sleep", "infinity"]
    assert fake.calls[-1][0] == ["openshell", "sandbox", "delete", name]


def test_each_sandbox_gets_its_own_name(fake):
    with open_sandbox() as first, open_sandbox() as second:
        assert first != second


def test_secrets_travel_in_the_environment_not_on_the_command_line(fake):
    with open_sandbox(env={"MY_TOKEN": "s3cret"}):
        pass
    argv, kwargs = fake.calls[0]
    assert argv[argv.index("--env-from") + 1] == "MY_TOKEN"
    assert kwargs["env"]["MY_TOKEN"] == "s3cret"
    assert all("s3cret" not in part for call, _ in fake.calls for part in call)


def test_the_sandbox_is_deleted_when_the_work_fails(fake):
    with pytest.raises(ZeroDivisionError):
        with open_sandbox():
            1 / 0
    assert fake.commands()[-1] == "delete"


def test_the_sandbox_is_deleted_when_it_cannot_be_created(fake):
    fake.fail_on = "create"
    with pytest.raises(SandboxError, match="boom"):
        with open_sandbox():
            pytest.fail("the body must not run")
    assert fake.commands()[-1] == "delete"


def test_a_sandbox_that_never_becomes_ready_is_an_error_and_is_deleted(fake, monkeypatch):
    fake.ready = False
    ticks = iter(range(0, 10_000, 60))
    monkeypatch.setattr(openshell.time, "monotonic", lambda: next(ticks))
    with pytest.raises(SandboxError, match="not ready"):
        with open_sandbox():
            pytest.fail("the body must not run")
    assert fake.commands()[-1] == "delete"


def test_exec_returns_the_result_without_raising(fake):
    fake.fail_on = "false"
    proc = openshell.exec("sb", ["false"])
    assert proc.returncode == 1
    assert fake.calls[0][0] == [
        "openshell", "sandbox", "exec", "-n", "sb", "--no-tty", "--no-login-shell", "--", "false",
    ]


def test_a_missing_openshell_is_a_sandbox_error(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("openshell")
    monkeypatch.setattr(openshell.subprocess, "run", missing)
    with pytest.raises(SandboxError, match="not installed"):
        openshell.exec("sb", ["true"])


def test_a_timed_out_command_keeps_its_partial_output(monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("openshell", 5, output=b"partial", stderr=b"e")
    monkeypatch.setattr(openshell.subprocess, "run", slow)
    with pytest.raises(SandboxTimeout) as caught:
        openshell.exec("sb", ["sleep", "9"])
    assert caught.value.stdout == b"partial" and caught.value.stderr == b"e"


def test_a_failed_delete_is_reported_on_stderr_and_does_not_raise(fake, capsys):
    fake.fail_on = "delete"
    openshell.delete("airlock-x-1234")
    err = capsys.readouterr().err
    assert "airlock-x-1234" in err and "boom" in err


def test_commands_never_read_the_callers_stdin(monkeypatch):
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(openshell.subprocess, "run", run)
    openshell.exec("sb", ["true"])
    assert seen["stdin"] is subprocess.DEVNULL
