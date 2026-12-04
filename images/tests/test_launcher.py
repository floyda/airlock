import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from airlock_sandbox import launcher
from airlock_sandbox.openshell import SandboxError


class FakeSandboxes:
    """Stands in for the openshell and transfer modules; keeps a log of what happened."""

    def __init__(self):
        self.log: list[tuple] = []
        self.alive: set[str] = set()
        self.codes: dict[str, int] = {}      # text found in a command -> exit status
        self.stdout = b"out"
        self.scorecard = True
        self.raise_on_exec = False

    @contextmanager
    def sandbox(self, prefix, *, image, policy, env=None):
        name = f"{prefix}-{len(self.log)}"
        self.log.append(("create", prefix, Path(policy).name, sorted(env or {})))
        self.alive.add(name)
        try:
            yield name
        finally:
            self.alive.discard(name)
            self.log.append(("delete", prefix))

    def exec(self, name, argv, *, timeout=600):
        if self.raise_on_exec:
            raise SandboxError("lost contact")
        text = " ".join(argv)
        self.log.append(("exec", text))
        code = next((c for key, c in self.codes.items() if key in text), 0)
        return subprocess.CompletedProcess(argv, code, self.stdout, b"err")

    def push_dir(self, name, local, dest):
        self.log.append(("push", dest))

    def pull_dir(self, name, remote, local):
        self.log.append(("pull", remote))
        local.mkdir(parents=True, exist_ok=True)
        if remote == "/sandbox/out" and self.scorecard:
            (local / "scorecard.json").write_text("{}")
        if remote == "/sandbox/repo":
            (local / "notes.txt").write_bytes(self.stdout)


@pytest.fixture
def fake(monkeypatch):
    fake = FakeSandboxes()
    for name in ("sandbox", "exec"):
        monkeypatch.setattr(launcher.openshell, name, getattr(fake, name))
    for name in ("push_dir", "pull_dir"):
        monkeypatch.setattr(launcher.transfer, name, getattr(fake, name))
    return fake


def validate(tmp_path, **over):
    args = dict(source=tmp_path / "src", build_cmd="sh build.sh", built_dir="out",
                holdouts=tmp_path / "holdouts", out=tmp_path / "result")
    return launcher.validate(**(args | over))


def test_validation_builds_first_and_only_then_brings_in_the_hidden_tests(fake, tmp_path):
    assert validate(tmp_path) == 0
    kinds = [entry[:2] for entry in fake.log]
    assert kinds.index(("push", "/sandbox/holdouts")) > kinds.index(("delete", "airlock-build"))
    assert [e for e in fake.log if e[0] in ("create", "delete")] == [
        ("create", "airlock-build", "validator.yaml", []), ("delete", "airlock-build"),
        ("create", "airlock-test", "validator.yaml", []), ("delete", "airlock-test"),
    ]
    assert ("pull", "/sandbox/src/out") in fake.log and ("pull", "/sandbox/out") in fake.log
    assert (tmp_path / "result" / "build.log").read_bytes() == b"outerr"
    assert fake.alive == set()


def test_the_harness_exit_status_is_returned(fake, tmp_path):
    fake.codes = {"airlock-harness run": 1}
    assert validate(tmp_path) == 1


def test_a_failed_build_never_reaches_the_test_stage(fake, tmp_path):
    fake.codes = {"sh build.sh": 2}
    with pytest.raises(launcher.BuildFailed, match="exit status 2"):
        validate(tmp_path)
    assert not any(entry[:2] == ("create", "airlock-test") for entry in fake.log)
    assert (tmp_path / "result" / "build.log").is_file()
    assert fake.alive == set()


def test_a_missing_scorecard_is_a_sandbox_error_not_a_verdict(fake, tmp_path):
    fake.scorecard = False
    with pytest.raises(SandboxError, match="no scorecard"):
        validate(tmp_path)


def test_mutants_run_in_the_test_stage_and_the_worse_status_wins(fake, tmp_path):
    fake.codes = {"airlock-harness mutants": 1}
    assert validate(tmp_path, mutants=True) == 1
    assert any(e[0] == "exec" and "airlock-harness mutants" in e[1] and "/sandbox/out/mutants.json" in e[1] for e in fake.log)


@pytest.mark.parametrize("built_dir", ["../x", "/abs", "a/../../b", ""])
def test_the_built_folder_must_be_inside_the_source(fake, tmp_path, built_dir):
    with pytest.raises(ValueError):
        validate(tmp_path, built_dir=built_dir)
    assert fake.log == []


def worker(tmp_path, **over):
    token = tmp_path / "token"
    token.write_text("tok-12345\n")
    args = dict(repo=tmp_path / "repo", spec=tmp_path / "spec", command=["agent", "--go"],
                out=tmp_path / "result", token_file=token)
    return launcher.worker(**(args | over))


def test_a_worker_gets_the_repo_and_spec_and_only_the_repo_comes_back(fake, tmp_path):
    result = worker(tmp_path)
    assert result.exit_code == 0
    assert fake.log[0] == ("create", "airlock-worker", "worker.yaml", ["CLAUDE_CODE_OAUTH_TOKEN"])
    assert [e[1] for e in fake.log if e[0] == "push"] == ["/sandbox/repo", "/sandbox/spec"]
    assert [e[1] for e in fake.log if e[0] == "pull"] == ["/sandbox/repo"]
    run = next(e[1] for e in fake.log if e[0] == "exec")
    assert "cd /sandbox/repo" in run and run.endswith("agent --go")
    assert fake.log[-1] == ("delete", "airlock-worker")


def test_the_token_is_scrubbed_from_everything_copied_out(fake, tmp_path):
    fake.stdout = b"my token is tok-12345, honest"
    result = worker(tmp_path)
    assert result.token_seen is True
    for path in (tmp_path / "result" / "stdout.txt", tmp_path / "result" / "repo" / "notes.txt"):
        assert path.read_bytes() == b"my token is <redacted>, honest"


def test_no_token_file_means_no_token(fake, tmp_path):
    result = worker(tmp_path, token_file=tmp_path / "absent")
    assert fake.log[0][3] == [] and result.token_seen is False


def test_the_worker_sandbox_is_deleted_when_the_run_breaks(fake, tmp_path):
    fake.raise_on_exec = True
    with pytest.raises(SandboxError):
        worker(tmp_path)
    assert fake.alive == set()
