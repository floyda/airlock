import subprocess
from pathlib import Path

import pytest

from airlock_sandbox import session
from airlock_sandbox.openshell import SandboxError
from test_launcher import FakeSandboxes, fake  # noqa: F401  (the fixture)


def open_worker(tmp_path, **over):
    args = dict(repo=tmp_path / "repo", spec=tmp_path / "spec")
    return session.open_worker(**(args | over))


def test_opening_starts_one_sandbox_and_puts_the_repo_and_spec_in_it(fake, tmp_path):
    started: list[str] = []
    sb = open_worker(tmp_path, on_start=started.append)
    assert started == [sb.name] and sb.name in fake.alive
    assert [e for e in fake.log if e[0] in ("create", "push")] == [
        ("create", "airlock-worker", "worker.yaml", [], []), ("push", "/sandbox/repo"), ("push", "/sandbox/spec")]
    sb.close()
    assert fake.alive == set()


def test_a_credential_goes_to_a_provider_and_never_into_the_sandbox(fake, tmp_path):
    sb = open_worker(tmp_path, credential=session.Credential("subscription", "tok-12345"))
    assert ("provider", "airlock-model", "airlock-model.json", {"CLAUDE_CODE_OAUTH_TOKEN": "tok-12345"}) in fake.log
    assert ("create", "airlock-worker", "worker.yaml", [], ["airlock-model"]) in fake.log
    sb.close()


def test_a_failure_while_opening_deletes_the_sandbox(fake, tmp_path, monkeypatch):
    def broken(name, local, dest):
        raise SandboxError("upload failed")

    monkeypatch.setattr(session.transfer, "push_dir", broken)
    with pytest.raises(SandboxError, match="upload failed"):
        open_worker(tmp_path)
    assert fake.alive == set()


def test_several_commands_run_in_the_same_sandbox(fake, tmp_path):
    sb = open_worker(tmp_path)
    first = sb.run(["agent", "one"])
    second = sb.run(["agent", "two"])
    execs = [e[1] for e in fake.log if e[0] == "exec"]
    assert len(execs) == 2 and execs[0].endswith("sh agent one") and execs[1].endswith("sh agent two")
    assert "/tmp/airlock-run.pid" in execs[0] and "cd /sandbox/repo" in execs[0]
    assert first == session.Ran(0, b"out", b"err") and second.exit_code == 0
    assert len([e for e in fake.log if e[0] == "create"]) == 1
    sb.close()


def test_output_is_redacted_and_the_sighting_is_reported(fake, tmp_path):
    fake.stdout, fake.stderr = b"a tok-12345 b", b"clean"
    sb = open_worker(tmp_path, credential=session.Credential("subscription", "tok-12345"))
    ran = sb.run(["agent"])
    assert ran.stdout == b"a <redacted> b" and ran.stderr == b"clean" and ran.secret_seen is True
    sb.close()


def test_lines_are_redacted_before_the_caller_sees_them(fake, tmp_path):
    fake.stdout = b"one\ntok-12345 two\n"
    sb = open_worker(tmp_path, credential=session.Credential("subscription", "tok-12345"))
    seen: list[bytes] = []
    ran = sb.run(["agent"], on_line=seen.append)
    assert seen == [b"one\n", b"<redacted> two\n"] and ran.stdout == b"" and ran.secret_seen is True
    sb.close()


def test_the_session_redacts_what_its_caller_decoded_from_the_output(fake, tmp_path):
    sb = open_worker(tmp_path, credential=session.Credential("subscription", "tok-12345"))
    assert sb.redact(b"said tok-12345") == b"said <redacted>"
    sb.close()
    plain = open_worker(tmp_path)
    assert plain.redact(b"said tok-12345") == b"said tok-12345"
    plain.close()


def test_a_command_past_its_limit_is_ended_inside_the_sandbox_which_stays_up(fake, tmp_path):
    fake.timeout_on = "agent"
    sb = open_worker(tmp_path)
    ran = sb.run(["agent"], timeout=5)
    assert ran.timed_out is True and ran.exit_code is None and ran.stdout == b"partial"
    last = [e[1] for e in fake.log if e[0] == "exec"][-1]
    assert "kill -KILL" in last and "/tmp/airlock-run.pid" in last
    assert sb.name in fake.alive
    sb.close()


def test_the_repo_is_copied_out_when_it_is_clean(fake, tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "a.txt").write_text("hello")
    fake.repo_tree = tree
    sb = open_worker(tmp_path, credential=session.Credential("subscription", "tok-12345"))
    assert sb.pull_repo(tmp_path / "got") is None
    assert (tmp_path / "got" / "a.txt").read_text() == "hello"
    sb.close()


def test_a_repo_holding_the_secret_is_withheld(fake, tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "a.txt").write_text("x tok-12345 y")
    fake.repo_tree = tree
    sb = open_worker(tmp_path, credential=session.Credential("subscription", "tok-12345"))
    assert sb.pull_repo(tmp_path / "got") == "the token is in a file's contents"
    assert not (tmp_path / "got").exists()
    sb.close()


def test_the_destination_must_not_exist(fake, tmp_path):
    sb = open_worker(tmp_path)
    (tmp_path / "got").mkdir()
    with pytest.raises(ValueError, match="already exists"):
        sb.pull_repo(tmp_path / "got")
    sb.close()


def test_the_state_is_the_sandboxes_and_closing_twice_is_harmless(fake, tmp_path):
    sb = open_worker(tmp_path)
    fake.state = "phase Error, exit code 143"
    assert sb.state() == "phase Error, exit code 143"
    sb.close()
    sb.close()
    assert fake.alive == set()


def test_a_sandbox_error_from_the_session_never_carries_the_secret(fake, tmp_path):
    sb = open_worker(tmp_path, credential=session.Credential("subscription", "tok-12345"))
    fake.raise_on_pull = SandboxError("packing /sandbox/repo failed: tar: ./tok-12345: Cannot open")
    with pytest.raises(SandboxError) as caught:
        sb.pull_repo(tmp_path / "got")
    assert "tok-12345" not in str(caught.value) and "packing /sandbox/repo failed" in str(caught.value)
    fake.raise_on_pull = None
    fake.raise_on_exec = True
    with pytest.raises(SandboxError):
        sb.run(["agent"])
    sb.close()


def test_a_failure_while_opening_never_carries_the_secret(fake, tmp_path, monkeypatch):
    def broken(name, local, dest):
        raise SandboxError("tar: ./tok-12345: Cannot open")

    monkeypatch.setattr(session.transfer, "push_dir", broken)
    with pytest.raises(SandboxError) as caught:
        open_worker(tmp_path, credential=session.Credential("subscription", "tok-12345"))
    assert "tok-12345" not in str(caught.value) and "Cannot open" in str(caught.value)
    assert fake.alive == set()


def test_an_error_passed_on_at_exit_never_carries_the_secret(fake, tmp_path, monkeypatch):
    sb = open_worker(tmp_path, credential=session.Credential("subscription", "tok-12345"))

    def broken(*exc_info):
        raise SandboxError("not Ready: tok-12345")

    monkeypatch.setattr(sb._stack, "__exit__", broken)
    with pytest.raises(SandboxError) as caught:
        with sb:
            pass
    assert "tok-12345" not in str(caught.value) and "not Ready" in str(caught.value)


def test_a_command_is_ended_when_the_line_handler_raises(fake, tmp_path):
    fake.stdout = b"one\n"
    sb = open_worker(tmp_path)

    def boom(line):
        raise RuntimeError("handler failed")

    with pytest.raises(RuntimeError, match="handler failed"):
        sb.run(["agent"], on_line=boom)
    assert "kill -KILL" in [e[1] for e in fake.log if e[0] == "exec"][-1]
    assert sb.name in fake.alive
    sb.close()


def test_ending_a_command_clears_its_pid_file(fake, tmp_path):
    fake.timeout_on = "agent"
    sb = open_worker(tmp_path)
    sb.run(["agent"], timeout=5)
    assert "rm -f /tmp/airlock-run.pid" in [e[1] for e in fake.log if e[0] == "exec"][-1]
    sb.close()


def test_an_api_key_goes_to_its_own_provider(fake, tmp_path):
    sb = open_worker(tmp_path, credential=session.Credential("api_key", "key-98765"))
    assert ("provider", "airlock-model-key", "airlock-model-key.json", {"ANTHROPIC_API_KEY": "key-98765"}) in fake.log
    assert ("create", "airlock-worker", "worker.yaml", [], ["airlock-model-key"]) in fake.log
    sb.close()
