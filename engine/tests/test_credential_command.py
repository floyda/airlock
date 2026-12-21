"""A lane's credential from a command: how the lane file names one, what `check` asks of it, and how the secret it
prints is held, which is just as one read from a file is."""
import json
import sys
from pathlib import Path

import pytest

from airlock_sandbox import guard, session

from airlock_engine import checks, cli, control, forge, lanes, sandboxes
from airlock_engine.context import Services
from airlock_engine.faults import Fault
from engine_helpers import LANES, FakeSandboxes, FakeSession, commits

SECRET = "tok-from-a-command-4207"


def printing(code: str) -> tuple[str, ...]:
    """A credential command: this Python, running code. Its path is absolute, as a program named by path must be."""
    return (sys.executable, "-c", code)


def with_credential(project: Path, credential: str) -> Path:
    """The toy lane with a credential, and so with a model that has a price, which `check` asks of such a lane."""
    text = LANES.replace("    budgets:", f"    credential: {credential}\n    budgets:")
    (project / "lanes.yaml").write_text(text.replace("model: test-model", "model: claude-haiku-5-5"))
    return project / "lanes.yaml"


def flow(command: tuple[str, ...]) -> str:
    return json.dumps(list(command))   # JSON is YAML, quoted whatever the code holds


@pytest.mark.parametrize("credential, says", [
    ("{kind: api_key, file: key, command: [pass, show, key]}", "a file or a command, and not both"),
    ("{kind: api_key}", "a file or a command, and not both"),
    ("{kind: api_key, command: []}", "must name a program"),
    ("{kind: api_key, command: ['', show]}", "must name a program"),
    ("{kind: api_key, command: [bin/pass, show]}", "a name looked up on PATH, or an absolute path"),
])
def test_a_credential_naming_both_a_file_and_a_command_or_neither_or_no_program_is_refused(project, credential, says):
    with pytest.raises(lanes.LaneError) as caught:
        lanes.load(with_credential(project, credential))
    assert any("lanes.toy.credential" in problem and says in problem for problem in caught.value.problems)


def test_a_credential_command_is_kept_as_written_with_no_file(project):
    lane = lanes.load(with_credential(project, "{kind: subscription, command: [pass, show, airlock/key]}")).lanes["toy"]
    assert lane.credential.command == ("pass", "show", "airlock/key") and lane.credential.file is None


def test_check_looks_the_credential_commands_program_up_on_the_path_and_never_runs_it(project, tmp_path, monkeypatch):
    ran = tmp_path / "ran"
    command = printing(f"open({str(ran)!r}, 'w')")
    assert lanes.problems(lanes.load(with_credential(project, f"{{kind: api_key, command: {flow(command)}}}"))) == []
    assert not ran.exists()
    monkeypatch.setenv("PATH", str(tmp_path))
    config = lanes.load(with_credential(project, "{kind: api_key, command: [no-such-store, show]}"))
    assert lanes.problems(config) == ["lane toy: credential command's program not found: no-such-store"]


def test_a_credential_command_leaves_the_file_guards_nothing_to_find(project):
    config = lanes.load(with_credential(project, "{kind: api_key, command: [pass, show, key]}"))
    assert lanes.credential_files(config) == []
    assert control._misplaced(project / "spec" / "SPEC.md", config) is None


def _opened(monkeypatch, credential: lanes.Credential) -> session.Credential:
    seen: dict = {}
    monkeypatch.setattr(sandboxes.session, "open_worker", lambda **kwargs: seen.update(kwargs))
    sandboxes.Real().open_worker(bundle=Path("b"), branch="t", identity=("n", "e"), spec=Path("s"),
                                 credential=credential, on_start=lambda name: None)
    return seen["credential"]


def test_the_credential_commands_output_is_the_secret_and_goes_to_the_session_as_one_read_from_a_file_does(
        monkeypatch, tmp_path):
    (tmp_path / "key").write_text(f"{SECRET}\n")
    from_file = _opened(monkeypatch, lanes.Credential(kind="api_key", file=tmp_path / "key"))
    from_command = _opened(monkeypatch, lanes.Credential(kind="api_key", command=printing(f"print({SECRET!r})")))
    assert from_command == from_file == session.Credential("api_key", SECRET)


def test_the_credential_command_runs_afresh_at_each_worker_start(monkeypatch, tmp_path):
    count = tmp_path / "count"
    code = (f"import pathlib; p = pathlib.Path({str(count)!r}); n = len(p.read_text()) if p.exists() else 0; "
            f"p.write_text('x' * (n + 1)); print('tok-' + str(n + 1))")
    credential = lanes.Credential(kind="subscription", command=printing(code))
    assert [_opened(monkeypatch, credential).secret for _ in range(2)] == ["tok-1", "tok-2"]


@pytest.mark.parametrize("code, says", [
    (f"import sys; print({SECRET!r}); print({SECRET!r}, file=sys.stderr); sys.exit(3)", "exited with status 3"),
    (f"import sys; print({SECRET!r}, file=sys.stderr)", "printed nothing"),
    ("import sys; sys.stdout.buffer.write(b'\\xff\\xfe')", "not UTF-8 text"),
    (f"import sys, time; print({SECRET!r}, flush=True); time.sleep(30)", "ran past 1s"),
])
def test_a_credential_command_that_fails_prints_nothing_or_hangs_is_misconfigured_and_nothing_it_printed_is_shown(
        monkeypatch, code, says):
    monkeypatch.setattr(sandboxes, "COMMAND_SECONDS", 1)
    with pytest.raises(Fault) as caught:
        sandboxes.secret(lanes.Credential(kind="api_key", command=printing(code)))
    assert caught.value.kind == "misconfigured" and says in caught.value.detail
    assert caught.value.detail.endswith(sys.executable) and SECRET not in str(caught.value)
    assert caught.value.__cause__ is None and (caught.value.__context__ is None or caught.value.__suppress_context__)


def test_a_credential_command_whose_program_cannot_be_started_is_misconfigured():
    with pytest.raises(Fault) as caught:
        sandboxes.secret(lanes.Credential(kind="api_key", command=("/nowhere/no-such-store", "show")))
    assert (caught.value.kind, caught.value.detail) == (
        "misconfigured", "the credential command could not be started: /nowhere/no-such-store")


class Redacting(FakeSession):
    """The fake session, redacting each line as it comes, as the real one does."""

    def run(self, command, *, timeout=3600, on_line=None):
        return super().run(command, timeout=timeout, on_line=lambda line: on_line(self.redact(line)))


class Secretive(FakeSandboxes):
    """The fake sandboxes, but the secret is the one the real adapter gets from the lane's credential."""

    def open_worker(self, *, credential, **kwargs):
        self.secret = sandboxes.secret(credential)
        opened = super().open_worker(credential=credential, **kwargs)
        return Redacting(self, opened.name, opened.repo)


def test_a_secret_from_a_command_is_redacted_and_scanned_for_and_reaches_no_log_ledger_or_live_view(
        project, tmp_path, monkeypatch, capsys):
    box = Secretive(tmp_path / "sandboxes")
    monkeypatch.setattr(cli, "SERVICES", Services(sandboxes=box, forge=forge.Local(sleep=lambda seconds: None)))
    monkeypatch.setattr(FakeSession, "scan", lambda self, clone, before, after:
                        guard.scan_commits(clone, before, after, self.box.secret))
    box.rounds.append(commits("thing.py", content=f"key = {SECRET}\n", text=f"the token is {SECRET}."))
    with_credential(project, f"{{kind: api_key, command: {flow(printing(f'print({SECRET!r})'))}}}")
    code = cli.main(["run", "--lanes", str(project / "lanes.yaml"), "--lane", "toy", "--once"])
    shown = capsys.readouterr()
    assert code == 2 and "secret_in_repo" in shown.out and box.secret == SECRET
    assert SECRET not in shown.out + shown.err
    kept = [each for each in (project / ".airlock").rglob("*") if each.is_file()]
    assert kept and not [each for each in kept if SECRET.encode() in each.read_bytes()]


def test_check_notes_a_credential_file_others_may_read_and_says_nothing_of_one_only_its_owner_may(project):
    key = project / "key"
    key.write_text(f"{SECRET}\n")
    path = with_credential(project, "{kind: api_key, file: key}")
    key.chmod(0o644)
    assert f"lane toy: the credential file can be read or changed by others than its owner (mode 644); chmod 600 {key.resolve()}" in checks.notes(path, actions=lambda repo: False)
    key.chmod(0o600)
    assert not any("credential file" in note for note in checks.notes(path, actions=lambda repo: False))
    with_credential(project, "{kind: api_key, command: [pass, show, key]}")
    assert not any("credential file" in note for note in checks.notes(path, actions=lambda repo: False))
