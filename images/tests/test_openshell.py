import json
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
        self.missing_provider = False
        self.exported: dict = {}
        self.uploaded: dict | None = None
        self.state: bytes | None = None   # what `sandbox get -o json` prints; None makes it fail

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if argv[1:3] == ["sandbox", "create"]:
            self.created.append(argv[argv.index("--name") + 1])   # listed even when the create then fails
        if self.fail_on and self.fail_on in argv:
            return subprocess.CompletedProcess(argv, 1, b"", b"boom")
        if argv[1:3] == ["provider", "get"] and self.missing_provider:
            return subprocess.CompletedProcess(argv, 1, b"", b"not found")
        if argv[1:3] == ["profile", "export"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.exported).encode(), b"")
        if argv[1:3] == ["profile", "update"]:
            self.uploaded = json.loads(Path(argv[argv.index("--file") + 1]).read_text())
        if argv[1:3] == ["sandbox", "get"]:
            if self.state is None:
                return subprocess.CompletedProcess(argv, 1, b"", b"gone")
            return subprocess.CompletedProcess(argv, 0, self.state, b"")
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
    assert create[-4:] == ["--", "tail", "-f", "/dev/null"]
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
    fake.created.append("airlock-x-1234")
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


def test_a_sandbox_can_be_given_a_provider(fake):
    with open_sandbox(providers=["vault"]):
        pass
    create = fake.calls[0][0]
    assert create[create.index("--provider") + 1] == "vault"


def provider_calls(fake):
    return [argv[1:] for argv, _ in fake.calls]


@pytest.fixture
def profile(tmp_path):
    path = tmp_path / "vault.json"
    path.write_text(json.dumps({"id": "vault", "endpoints": [{"host": "a.example", "port": 443}]}))
    return path


def test_a_new_provider_gets_its_profile_and_its_credential_from_the_environment(fake, profile):
    fake.fail_on = "export"   # the profile is not there yet
    fake.missing_provider = True
    openshell.provider("vault", profile=profile, credential={"MY_TOKEN": "s3cret"})
    calls = provider_calls(fake)
    assert ["profile", "import", "-f", str(profile)] in calls
    assert calls[-1] == ["provider", "create", "--name", "vault", "--type", "vault", "--credential", "MY_TOKEN"]
    assert fake.calls[-1][1]["env"]["MY_TOKEN"] == "s3cret"
    assert all("s3cret" not in part for argv, _ in fake.calls for part in argv)


def test_an_existing_provider_is_given_the_current_credential(fake, profile):
    fake.exported = {"id": "vault", "resource_version": 4, "source": "user",
                     "endpoints": [{"host": "a.example", "port": 443, "query_param": ""}]}
    openshell.provider("vault", profile=profile, credential={"MY_TOKEN": "n3w"})
    calls = provider_calls(fake)
    # The gateway's profile already says everything the file says, so it is left alone.
    assert not any(call[:2] in (["profile", "import"], ["profile", "update"]) for call in calls)
    assert calls[-1] == ["provider", "update", "vault", "--credential", "MY_TOKEN"]
    assert fake.calls[-1][1]["env"]["MY_TOKEN"] == "n3w"


def test_a_profile_that_differs_from_the_file_is_updated_at_its_current_version(fake, profile):
    fake.exported = {"id": "vault", "resource_version": 4, "endpoints": [{"host": "old.example", "port": 443}]}
    openshell.provider("vault", profile=profile, credential={"MY_TOKEN": "n3w"})
    update = next(argv for argv, _ in fake.calls if argv[1:3] == ["profile", "update"])
    assert update[-1] == "vault"
    assert fake.uploaded == {"id": "vault", "resource_version": 4, "endpoints": [{"host": "a.example", "port": 443}]}


def state(phase="Ready", exit_code=None, conditions=()):
    return json.dumps({"name": "x", "phase": phase, "exit_code": exit_code, "conditions": list(conditions)}).encode()


DEAD = state("Error", 143, [
    {"type": "Ready", "status": "False", "reason": "MainProcessFailed",
     "message": "Canonical main process exited with status 143"},
    {"type": "Scheduled", "status": "True", "reason": "Ok", "message": "fine"},
])


def test_a_failure_in_a_sandbox_that_is_not_ready_says_why(fake):
    fake.state = DEAD
    with pytest.raises(SandboxError) as caught:
        with open_sandbox() as name:
            raise SandboxError("packing /sandbox/repo failed")
    text = str(caught.value)
    assert text.startswith("packing /sandbox/repo failed")
    assert f"{name}: phase Error, exit code 143" in text
    assert "MainProcessFailed: Canonical main process exited with status 143" in text
    assert "\n" not in text and "fine" not in text
    assert [argv[1:5] for argv, _ in fake.calls if argv[2] == "get"] == [["sandbox", "get", name, "-o"]]
    assert fake.commands()[-1] == "delete"


def test_the_state_is_read_before_the_sandbox_is_deleted(fake):
    fake.state = DEAD
    with pytest.raises(SandboxError):
        with open_sandbox():
            raise SandboxError("x")
    assert fake.commands()[-3:] == ["get", "list", "delete"]   # delete looks for the sandbox first


def test_a_failure_in_a_ready_sandbox_is_left_as_it_was(fake):
    fake.state = state()
    with pytest.raises(SandboxError) as caught:
        with open_sandbox():
            raise SandboxError("plain")
    assert str(caught.value) == "plain"


@pytest.mark.parametrize("unreadable", [None, b"not json", b"[]"])
def test_a_state_that_cannot_be_read_never_masks_the_error(fake, unreadable):
    fake.state = unreadable
    with pytest.raises(SandboxError) as caught:
        with open_sandbox():
            raise SandboxError("plain")
    assert str(caught.value) == "plain"


def test_a_timeout_stays_a_timeout_with_its_output_and_gains_the_reason(fake):
    fake.state = DEAD
    with pytest.raises(SandboxTimeout) as caught:
        with open_sandbox():
            raise SandboxTimeout("too slow", b"so far", b"e")
    assert caught.value.stdout == b"so far" and caught.value.stderr == b"e"
    assert "too slow" in str(caught.value) and "MainProcessFailed" in str(caught.value)


def test_other_exceptions_pass_through_without_a_state_read(fake):
    fake.state = DEAD
    with pytest.raises(ZeroDivisionError):
        with open_sandbox():
            1 / 0
    assert "get" not in fake.commands()


def test_a_sandbox_that_never_becomes_ready_says_its_phase(fake, monkeypatch):
    fake.ready = False
    fake.state = state("Provisioning", conditions=[{"type": "Ready", "status": "False", "reason": "Pulling", "message": "slow"}])
    ticks = iter(range(0, 10_000, 60))
    monkeypatch.setattr(openshell.time, "monotonic", lambda: next(ticks))
    with pytest.raises(SandboxError, match="phase Provisioning.*Pulling: slow"):
        with open_sandbox():
            pytest.fail("the body must not run")


def test_a_sandbox_is_named_and_owned_before_it_is_created(monkeypatch):
    from airlock_sandbox import owners
    seen: list[tuple] = []
    monkeypatch.setattr(openshell, "_create", lambda name, *rest: seen.append(("create", name, owners.is_owned(name))))
    monkeypatch.setattr(openshell, "delete", lambda name: seen.append(("delete", name)))
    with openshell.sandbox("airlock-worker", image="i", policy=Path("p.yaml"),
                           on_name=lambda name: seen.append(("named", name, owners.is_owned(name)))) as name:
        pass
    assert seen == [("named", name, True), ("create", name, True), ("delete", name)]
    assert owners.is_owned(name) is False


def test_a_sandbox_that_fails_to_boot_was_still_named_and_is_still_deleted(monkeypatch):
    seen: list[str] = []

    def no_boot(name, *rest):
        raise openshell.SandboxError("no capacity")

    monkeypatch.setattr(openshell, "_create", no_boot)
    monkeypatch.setattr(openshell, "state_note", lambda name: "")
    monkeypatch.setattr(openshell, "delete", lambda name: seen.append(f"delete {name}"))
    with pytest.raises(openshell.SandboxError):
        with openshell.sandbox("airlock-worker", image="i", policy=Path("p.yaml"), on_name=seen.append):
            pass
    assert len(seen) == 2 and seen[1] == f"delete {seen[0]}"


def test_a_sandbox_that_is_not_listed_gets_no_delete_call(fake, capsys):
    openshell.delete("airlock-x-0000")
    assert fake.commands() == ["list"]
    assert capsys.readouterr().err == ""


def test_a_list_that_fails_still_leads_to_a_delete_attempt(fake):
    fake.fail_on = "list"
    openshell.delete("airlock-x-0000")
    assert fake.commands() == ["list", "delete"]
