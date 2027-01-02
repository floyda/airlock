import io
import os
import shutil
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from airlock_sandbox import launcher, openshell
from airlock_sandbox.openshell import SandboxError, SandboxTimeout

REAL_PULL = launcher.transfer.pull_dir


class FakeSandboxes:
    """Stands in for the openshell and transfer modules; keeps a log of what happened."""

    def __init__(self):
        self.log: list[tuple] = []
        self.alive: set[str] = set()
        self.codes: dict[str, int] = {}      # text found in a command -> exit status
        self.stdout = b"out"
        self.stderr = b"err"
        self.results: dict[str, bytes] = {"scorecard.json": b'{"schema_version": 1}'}  # what the test stage leaves
        self.timeout_on: str | None = None   # text in a command that makes it time out
        self.raise_on_exec = False
        self.raise_on_pull: BaseException | None = None
        self.repo_tree: Path | None = None   # copied out of the sandbox as /sandbox/repo
        self.state = ""                      # what state_note reports
        self.built_bytes = 10                # the size of the archive pull_capped brings back
        self.outputs: dict[str, bytes] = {}  # text found in a command -> its standard output, in place of stdout
        self.ready = True                    # what openshell.ready says of every sandbox
        self.raise_on_pull_capped: BaseException | None = None
        self.created: list[dict] = []        # each sandbox as it was created: its prefix, image and policy text
        self.log_timeouts: list[int] = []    # the time limit of each command whose output went to a log

    def provider(self, name, *, profile, credential):
        self.log.append(("provider", name, Path(profile).name, dict(credential)))

    @contextmanager
    def sandbox(self, prefix, *, image, policy, env=None, providers=(), on_name=None):
        name = f"{prefix}-{len(self.log)}"
        if on_name is not None:
            on_name(name)
            self.log.append(("named", prefix))
        self.log.append(("create", prefix, Path(policy).name, sorted(env or {}), list(providers)))
        self.created.append({"prefix": prefix, "image": image, "policy": Path(policy).read_text()})
        self.alive.add(name)
        try:
            yield name
        finally:
            self.alive.discard(name)
            self.log.append(("delete", prefix))

    def delete(self, name):
        self.log.append(("kill", name))
        self.alive.discard(name)

    def exec(self, name, argv, *, timeout=600, on_start=None):
        if self.raise_on_exec:
            raise SandboxError("lost contact")
        text = " ".join(argv)
        self.log.append(("exec", text))
        if self.timeout_on and self.timeout_on in text:
            raise SandboxTimeout("timed out", stdout=b"partial", stderr=b"")
        code = next((c for key, c in self.codes.items() if key in text), 0)
        out = next((o for key, o in self.outputs.items() if key in text), self.stdout)
        return subprocess.CompletedProcess(argv, code, out, self.stderr)

    def exec_log(self, name, argv, log, *, keep, timeout=600):
        self.log_timeouts.append(timeout)
        self.log.append(("keep", keep))
        try:
            proc = self.exec(name, argv, timeout=timeout)
        except SandboxTimeout as exc:
            log.write(exc.stdout + exc.stderr)
            raise
        log.write(proc.stdout + proc.stderr)
        return subprocess.CompletedProcess(argv, proc.returncode, b"", b"")

    def is_ready(self, name):
        return self.ready

    def stream(self, name, argv, *, on_line, timeout=600, on_start=None):
        proc = self.exec(name, argv, timeout=timeout)
        for line in proc.stdout.splitlines(keepends=True):
            on_line(line)
        return subprocess.CompletedProcess(argv, proc.returncode, b"", proc.stderr)

    def state_note(self, name):
        return self.state

    def push_dir(self, name, local, dest):
        self.log.append(("push", dest))

    def push_file(self, name, local, dest):
        self.log.append(("file", dest))

    def pull_file(self, name, remote, local):
        self.log.append(("pull-file", remote))
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(b"x" * self.built_bytes)

    def pull_capped(self, name, remote, local, *, limit):
        self.log.append(("pull-capped", remote, limit))
        if self.raise_on_pull_capped is not None:
            raise self.raise_on_pull_capped
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(b"x" * self.built_bytes)

    def pull_dir(self, name, remote, local):
        self.log.append(("pull", remote))
        if self.raise_on_pull is not None:
            raise self.raise_on_pull
        local.mkdir(parents=True, exist_ok=True)
        if remote == "/sandbox/results":
            for name, data in self.results.items():
                (local / name).write_bytes(data)
        if remote == "/sandbox/repo" and self.repo_tree is not None:
            shutil.copytree(self.repo_tree, local, symlinks=True, dirs_exist_ok=True)


@pytest.fixture
def fake(monkeypatch):
    fake = FakeSandboxes()
    for name in ("sandbox", "exec", "exec_log", "stream", "state_note", "provider", "delete"):
        monkeypatch.setattr(launcher.openshell, name, getattr(fake, name))
    monkeypatch.setattr(launcher.openshell, "ready", fake.is_ready)
    for name in ("push_dir", "pull_dir", "push_file", "pull_file", "pull_capped"):
        monkeypatch.setattr(launcher.transfer, name, getattr(fake, name))
    fake.outputs["mktemp"] = PACKED % b"0 10"   # what packing prints: the fresh folder, tar's status, the size
    return fake


OUT = "/sandbox/.airlock-out-Ab12Cd34"
PACKED = OUT.encode() + b" %s\n"


def validate(tmp_path, **over):
    args = dict(source=tmp_path / "src", build_cmd="sh build.sh", built_dir="out",
                holdouts=tmp_path / "holdouts", out=tmp_path / "result")
    return launcher.validate(**(args | over))


def test_the_build_sandbox_takes_the_given_policy_and_limit_and_the_test_sandbox_never_does(fake, tmp_path):
    validate(tmp_path, build_policy="version: 1\n# open\n", build_limit=42)
    build, test = fake.created
    assert (build["prefix"], test["prefix"]) == ("airlock-build", "airlock-test")
    assert build["policy"] == "version: 1\n# open\n"
    assert test["policy"] == (launcher.paths.POLICIES / "validator.yaml").read_text()
    assert fake.log_timeouts == [42]


def test_without_a_build_policy_both_sandboxes_take_the_validator_policy(fake, tmp_path):
    validate(tmp_path)
    plain = (launcher.paths.POLICIES / "validator.yaml").read_text()
    assert [each["policy"] for each in fake.created] == [plain, plain] and fake.log_timeouts == [1800]


def test_validation_builds_first_and_only_then_brings_in_the_hidden_tests(fake, tmp_path):
    assert validate(tmp_path) == 0
    kinds = [entry[:2] for entry in fake.log]
    assert kinds.index(("push", "/sandbox/holdouts")) > kinds.index(("delete", "airlock-build"))
    assert [e for e in fake.log if e[0] in ("create", "delete")] == [
        ("create", "airlock-build", "validator.yaml", [], []), ("delete", "airlock-build"),
        ("create", "airlock-test", "validator.yaml", [], []), ("delete", "airlock-test"),
    ]
    assert ("pull-capped", f"{OUT}/built.tar", 200 * 1024 * 1024) in fake.log and ("file", launcher.BUILT_IN) in fake.log
    assert ("pull", "/sandbox/src/out") not in fake.log and ("pull", "/sandbox/results") in fake.log
    assert (tmp_path / "result" / "scorecard.json").is_file()
    assert (tmp_path / "result" / "build.log").read_bytes() == b"outerr"
    assert ("keep", launcher.LOG_KEEP) in fake.log   # the build's output reaches the log through the cap
    assert fake.alive == set()


def test_the_archive_is_unpacked_under_the_harness_s_own_seal_writing_only_the_built_folder(fake, tmp_path):
    validate(tmp_path)
    (unpack,) = [text for kind, text in (e for e in fake.log if e[0] == "exec") if "tar -xf" in text]
    assert unpack == (f"sh -c {launcher.UNPACK} sh {launcher.BUILT_IN} {200 * 1024 * 1024} {launcher.UNPACK_STATUS} "
                      "/sandbox/built")
    sealed = unpack[unpack.index(launcher.HARNESS_PYTHON):unpack.index(" -- ")]
    assert "-I -m airlock_harness.sealed --seal" in sealed and '--write "$4"' in sealed
    assert '--read "$1"' in sealed and "--write" not in sealed.replace('--write "$4"', "")
    assert "--no-same-owner" in unpack and "--no-same-permissions" in unpack
    kinds = [entry[:2] for entry in fake.log]
    assert kinds.index(("exec", unpack)) < kinds.index(("push", "/sandbox/holdouts"))


@pytest.mark.parametrize("status, kind", [(b"s", "seal_unavailable"), (b"x", "no_results")])
def test_an_unpack_the_launcher_could_not_seal_or_start_is_the_harness_s_fault_not_the_build_s(fake, tmp_path,
                                                                                             status, kind):
    fake.codes["tar -xf"] = 127
    fake.outputs["tar -xf"] = status
    fake.stderr = b"the launcher's words\n"
    with pytest.raises(launcher.NoResults) as caught:
        validate(tmp_path)
    assert caught.value.kind == kind and not isinstance(caught.value, launcher.BuildFailed)
    assert (tmp_path / "result" / "harness.log").read_bytes() == b"the launcher's words\n"
    assert ("push", "/sandbox/holdouts") not in fake.log


def test_an_unpack_that_tar_itself_refuses_is_still_a_failed_build(fake, tmp_path):
    fake.codes["tar -xf"] = 2
    fake.outputs["tar -xf"] = b""
    with pytest.raises(launcher.BuildFailed, match="could not be unpacked"):
        validate(tmp_path)


def test_the_unpack_reports_the_launcher_s_own_status_on_its_output(tmp_path):
    """The script for real, with a stand-in for the sealed launcher that writes its status and exits 127."""
    import subprocess
    fake_python = tmp_path / "python"
    fake_python.write_text('#!/bin/sh\nprintf s >&3\nexit 127\n')
    fake_python.chmod(0o755)
    script = launcher.UNPACK.replace(launcher.HARNESS_PYTHON, str(fake_python))
    ran = subprocess.run(["sh", "-c", script, "sh", str(tmp_path / "a.tar"), "100", str(tmp_path / "status"),
                          str(tmp_path / "b")], capture_output=True)
    assert (ran.returncode, ran.stdout) == (127, b"s")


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
    fake.results = {}
    with pytest.raises(SandboxError, match="no scorecard"):
        validate(tmp_path)


def test_a_build_that_times_out_is_a_build_failure_with_its_partial_output(fake, tmp_path):
    fake.timeout_on = "sh build.sh"
    with pytest.raises(launcher.BuildFailed, match="timed out"):
        validate(tmp_path)
    log = (tmp_path / "result" / "build.log").read_bytes()
    assert log.startswith(b"partial") and b"timed out" in log
    assert fake.alive == set()


def test_a_build_that_leaves_no_built_folder_is_a_build_failure(fake, tmp_path):
    fake.codes = {"test -d": 1}
    with pytest.raises(launcher.BuildFailed, match="no folder"):
        validate(tmp_path)
    assert (tmp_path / "result" / "build.log").is_file()
    assert not any(entry[:2] == ("create", "airlock-test") for entry in fake.log)


def test_only_the_result_files_come_back_from_the_test_stage(fake, tmp_path):
    fake.results = {"scorecard.json": b"{}", "build.log": b"forged", "junk.txt": b"x"}
    assert validate(tmp_path) == 0
    assert sorted(p.name for p in (tmp_path / "result").iterdir()) == ["build.log", "scorecard.json"]
    assert (tmp_path / "result" / "build.log").read_bytes() == b"outerr"


@pytest.mark.parametrize("payload", [b"not json", b"[1, 2]"], ids=["not-json", "not-an-object"])
def test_a_result_that_is_not_a_json_object_is_a_sandbox_error(fake, tmp_path, payload):
    fake.results = {"scorecard.json": payload}
    with pytest.raises(SandboxError, match="scorecard.json"):
        validate(tmp_path)
    assert not (tmp_path / "result" / "scorecard.json").exists()


def test_stale_results_are_removed_before_a_new_validation(fake, tmp_path):
    out = tmp_path / "result"
    out.mkdir()
    for name in ("scorecard.json", "mutants.json", "build.log"):
        (out / name).write_bytes(b"old")
    fake.codes = {"sh build.sh": 2}
    with pytest.raises(launcher.BuildFailed):
        validate(tmp_path, mutants=True)
    assert not (out / "scorecard.json").exists() and not (out / "mutants.json").exists()
    assert (out / "build.log").read_bytes() == b"outerr"


def test_the_label_is_one_argument_in_the_equals_form(fake, tmp_path):
    validate(tmp_path, label="--evil")
    harness = next(e[1] for e in fake.log if e[0] == "exec" and "airlock-harness run" in e[1])
    assert "--build-label=--evil" in harness.split(" ")


def test_mutants_run_in_the_test_stage_and_the_worse_status_wins(fake, tmp_path):
    fake.codes = {"airlock-harness mutants": 1}
    fake.results["mutants.json"] = b"{}"
    assert validate(tmp_path, mutants=True) == 1
    assert (tmp_path / "result" / "mutants.json").is_file()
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


def make_tree(path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_bytes(data)
    return path


def make_git_repo(path: Path, secret: bytes, *, pack: bool) -> Path:
    """A repo whose first commit holds the secret and whose working tree no longer does."""
    env = {"PATH": os.environ["PATH"], "HOME": str(path),
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

    def git(*args):
        subprocess.run(["git", "-C", str(path), *args], check=True, env=env, capture_output=True)

    path.mkdir(parents=True)
    git("init", "-q")
    (path / "notes.txt").write_bytes(secret)
    git("add", "notes.txt")
    git("commit", "-q", "-m", "first")
    (path / "notes.txt").write_bytes(b"clean now")
    git("add", "notes.txt")
    git("commit", "-q", "-m", "second")
    if pack:
        git("gc", "-q", "--prune=now")
    return path


def test_a_worker_gets_the_repo_and_spec_and_only_the_repo_comes_back(fake, tmp_path):
    result = worker(tmp_path)
    assert result.exit_code == 0
    # The token goes to the provider; the sandbox is given the provider and no secret of its own.
    assert fake.log[0] == ("provider", "airlock-model", "airlock-model.json", {"CLAUDE_CODE_OAUTH_TOKEN": "tok-12345"})
    assert fake.log[1] == ("create", "airlock-worker", "worker.yaml", [], ["airlock-model"])
    assert [e[1] for e in fake.log if e[0] == "push"] == ["/sandbox/repo", "/sandbox/spec"]
    assert [e[1] for e in fake.log if e[0] == "pull"] == ["/sandbox/repo"]
    run = next(e[1] for e in fake.log if e[0] == "exec" and e[1].endswith("agent --go"))   # not the supervisor or a beat
    assert "cd /sandbox/repo" in run and run.endswith("agent --go")
    assert fake.log[-1] == ("delete", "airlock-worker")


def test_a_clean_repo_is_delivered(fake, tmp_path):
    fake.repo_tree = make_tree(tmp_path / "tree", {"notes.txt": b"clean"})
    result = worker(tmp_path)
    assert result.token_seen is False and result.withheld is None
    assert (tmp_path / "result" / "repo" / "notes.txt").read_bytes() == b"clean"


def test_output_is_redacted_before_anything_is_written(fake, tmp_path):
    fake.stdout = b"my token is tok-12345, honest"
    fake.stderr = b"tok-12345"
    result = worker(tmp_path)
    assert result.token_seen is True
    assert (tmp_path / "result" / "stdout.txt").read_bytes() == b"my token is <redacted>, honest"
    assert (tmp_path / "result" / "stderr.txt").read_bytes() == b"<redacted>"


def test_no_token_file_means_no_token(fake, tmp_path):
    result = worker(tmp_path, token_file=tmp_path / "absent")
    assert fake.log[0][3] == [] and result.token_seen is False


def test_the_worker_sandbox_is_deleted_when_the_run_breaks(fake, tmp_path):
    fake.raise_on_exec = True
    with pytest.raises(SandboxError):
        worker(tmp_path)
    assert fake.alive == set()


def test_a_secret_in_a_file_name_withholds_the_repo(fake, tmp_path):
    fake.repo_tree = make_tree(tmp_path / "tree", {"tok-12345.txt": b"x"})
    result = worker(tmp_path)
    assert result.token_seen is True and "path name" in result.withheld
    assert not (tmp_path / "result" / "repo").exists()


def test_a_secret_in_file_contents_withholds_the_repo_without_editing_it(fake, tmp_path):
    fake.repo_tree = make_tree(tmp_path / "tree", {"notes.txt": b"token tok-12345"})
    result = worker(tmp_path)
    assert result.token_seen is True and "contents" in result.withheld
    assert not (tmp_path / "result" / "repo").exists()


def test_a_secret_in_a_symlink_target_withholds_the_repo(fake, tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "link").symlink_to("tok-12345")
    fake.repo_tree = tree
    result = worker(tmp_path)
    assert result.token_seen is True and "symlink" in result.withheld
    assert not (tmp_path / "result" / "repo").exists()


@pytest.mark.parametrize("pack", [False, True], ids=["loose-objects", "packed-objects"])
def test_a_secret_only_in_git_history_withholds_the_repo(fake, tmp_path, pack):
    fake.repo_tree = make_git_repo(tmp_path / "tree", b"history has tok-12345", pack=pack)
    assert b"tok-12345" not in (fake.repo_tree / "notes.txt").read_bytes()
    result = worker(tmp_path)
    assert result.token_seen is True and "git object" in result.withheld
    assert not (tmp_path / "result" / "repo").exists()


@pytest.mark.parametrize("error", [
    SandboxError("lost contact"),
    tarfile.FilterError(tarfile.TarInfo("x")),
    KeyboardInterrupt(),
], ids=["sandbox-error", "tar-filter", "interrupt"])
def test_a_failed_pull_leaves_nothing_unredacted_in_out(fake, tmp_path, error):
    fake.stdout = b"tok-12345"
    fake.raise_on_pull = error
    with pytest.raises(type(error)):
        worker(tmp_path)
    leftovers = [p for p in (tmp_path / "result").rglob("*") if p.is_file()]
    assert all(b"tok-12345" not in p.read_bytes() for p in leftovers)
    assert not (tmp_path / "result" / "repo").exists()


def test_a_failed_copy_out_still_keeps_the_commands_redacted_output(fake, tmp_path):
    fake.stdout = b"ran, tok-12345"
    fake.stderr = b"warned"
    fake.raise_on_pull = SandboxError("not ready (phase: Error)")
    with pytest.raises(SandboxError, match="not ready"):
        worker(tmp_path)
    assert (tmp_path / "result" / "stdout.txt").read_bytes() == b"ran, <redacted>"
    assert (tmp_path / "result" / "stderr.txt").read_bytes() == b"warned"
    assert not (tmp_path / "result" / "repo").exists()


def test_a_command_that_never_finished_leaves_no_output_files(fake, tmp_path):
    fake.timeout_on = "agent"
    with pytest.raises(SandboxTimeout):
        worker(tmp_path)
    assert not [p for p in (tmp_path / "result").rglob("*")]


def test_the_reason_a_sandbox_died_survives_the_redaction(monkeypatch):
    exc = SandboxError("failed (sandbox x: phase Error; Ready False MainProcessFailed: exited with status 143)")
    assert "MainProcessFailed" in str(launcher._without(exc, "tok-12345"))


def test_an_absolute_symlink_in_the_pulled_archive_leaves_nothing_unredacted(fake, tmp_path, monkeypatch):
    archive = tmp_path / "evil.tar"
    with tarfile.open(archive, "w") as tar:
        link = tarfile.TarInfo("link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tar.addfile(link)
        payload = b"tok-12345"
        data = tarfile.TarInfo("notes.txt")
        data.size = len(payload)
        tar.addfile(data, io.BytesIO(payload))

    monkeypatch.setattr(launcher.openshell, "download", lambda name, remote, local: shutil.copy(archive, local))
    monkeypatch.setattr(launcher.transfer, "pull_dir", REAL_PULL)
    fake.stdout = b"tok-12345"
    with pytest.raises(SandboxError):
        worker(tmp_path)
    leftovers = [p for p in (tmp_path / "result").rglob("*") if p.is_file()]
    assert all(b"tok-12345" not in p.read_bytes() for p in leftovers)
    assert not (tmp_path / "result" / "repo").exists()


def test_a_repo_folder_already_in_out_is_refused(fake, tmp_path):
    (tmp_path / "result" / "repo").mkdir(parents=True)
    with pytest.raises(ValueError, match="already exists"):
        worker(tmp_path)
    assert fake.log == []


def test_a_sandbox_error_never_carries_the_token(fake, tmp_path):
    fake.raise_on_pull = SandboxError("packing /sandbox/repo failed: tar: ./tok-12345: Cannot open")
    with pytest.raises(SandboxError) as caught:
        worker(tmp_path)
    assert "tok-12345" not in str(caught.value)
    assert "packing /sandbox/repo failed" in str(caught.value)


def test_a_missing_scorecard_reports_what_the_harness_said(fake, tmp_path):
    fake.results = {}
    fake.stderr = b"noise\ngenerator generators/x: exit status 127\n"
    with pytest.raises(SandboxError, match="generator generators/x: exit status 127"):
        validate(tmp_path)


def test_a_worker_with_no_token_gets_no_provider(fake, tmp_path):
    worker(tmp_path, token_file=None)
    assert fake.log[0] == ("create", "airlock-worker", "worker.yaml", [], [])


def test_validation_reports_each_sandbox_as_it_starts(fake, tmp_path):
    started: list[tuple[str, str]] = []
    assert validate(tmp_path, on_start=lambda role, name: started.append((role, name))) == 0
    assert [role for role, _ in started] == ["build", "test"]
    assert started[0][1].startswith("airlock-build") and started[1][1].startswith("airlock-test")


def test_a_test_stage_past_its_limit_is_a_timeout_not_a_verdict(fake, tmp_path):
    fake.timeout_on = "airlock-harness run"
    with pytest.raises(SandboxTimeout):
        validate(tmp_path, test_limit=7)
    assert not (tmp_path / "result" / "scorecard.json").exists()
    assert fake.alive == set()


def test_the_test_limit_is_the_harness_runs_time_limit(fake, tmp_path, monkeypatch):
    limits: dict[str, int] = {}
    real = fake.exec

    def spy(name, argv, *, timeout=600):
        limits[" ".join(argv)[:19]] = timeout
        return real(name, argv, timeout=timeout)

    monkeypatch.setattr(launcher.openshell, "exec", spy)
    validate(tmp_path, test_limit=7)
    assert limits["airlock-harness run"] == 7


@pytest.mark.parametrize("results", [{}, {"scorecard.json": b"not json"}], ids=["missing", "not-json"])
def test_a_test_stage_that_ends_without_results_has_its_own_error_type(fake, tmp_path, results):
    fake.results = results
    fake.stderr = b"the harness's last words\n"
    with pytest.raises(launcher.NoResults, match="the harness said"):
        validate(tmp_path)


@pytest.mark.parametrize("said, kind", [
    (b"airlock-harness: seal_unavailable: Landlock is not available on this kernel\n", "seal_unavailable"),
    (b"usage: airlock-harness run ...\nairlock-harness: error: unrecognized arguments: --seal\n", "seal_unknown"),
    (b"airlock-harness: KeyError: 'x'\n", "no_results"),
    (b"", "no_results"),
])
def test_a_test_stage_without_results_says_what_kind_of_fault_and_keeps_the_harness_s_words(fake, tmp_path, said, kind):
    fake.results = {}
    fake.stderr = said
    with pytest.raises(launcher.NoResults) as caught:
        validate(tmp_path)
    assert caught.value.kind == kind
    assert (tmp_path / "result" / "harness.log").read_bytes() == said


def test_the_harness_s_words_are_kept_through_a_cap_and_gone_from_a_later_validation(fake, tmp_path):
    fake.results = {}
    fake.stderr = b"x" * (3 * launcher.HARNESS_LOG_KEEP) + b"the end\n"
    with pytest.raises(launcher.NoResults):
        validate(tmp_path)
    kept = (tmp_path / "result" / "harness.log").read_bytes()
    assert len(kept) == launcher.HARNESS_LOG_KEEP and kept.endswith(b"the end\n")
    fake.results = {"scorecard.json": b"{}"}
    validate(tmp_path)
    assert not (tmp_path / "result" / "harness.log").exists()


def test_other_failures_of_validation_are_not_taken_for_missing_results(fake, tmp_path):
    fake.raise_on_pull = SandboxError("not ready (phase: Error)")
    with pytest.raises(SandboxError) as caught:
        validate(tmp_path)
    assert not isinstance(caught.value, launcher.NoResults)


def test_each_validation_sandbox_is_reported_before_it_is_created(fake, tmp_path):
    told: list[tuple] = []
    assert validate(tmp_path, on_start=lambda role, name: told.append((role, name.rsplit("-", 1)[0]))) == 0
    assert told == [("build", "airlock-build"), ("test", "airlock-test")]
    order = [entry[:2] for entry in fake.log if entry[0] in ("named", "create")]
    assert order == [("named", "airlock-build"), ("create", "airlock-build"),
                     ("named", "airlock-test"), ("create", "airlock-test")]


def test_the_worker_command_keeps_the_heartbeat_going_while_it_runs_and_stops_it_after(fake, tmp_path, monkeypatch):
    import threading
    import time
    monkeypatch.setattr(launcher, "BEAT_EVERY_S", 0.01)

    def beats():
        return len([e for e in fake.log if e == ("exec", launcher.session.beat_command())])

    seen: dict[str, int] = {}
    real_run = launcher.session.WorkerSession.run

    def slow_run(self, command, **kw):
        seen["before"] = beats()                       # the first beat lands before the command starts
        deadline = time.monotonic() + 10
        while beats() < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        seen["during"] = beats()
        return real_run(self, command, **kw)

    monkeypatch.setattr(launcher.session.WorkerSession, "run", slow_run)
    worker(tmp_path)
    assert seen["before"] >= 1 and seen["during"] >= 4
    after = beats()
    threading.Event().wait(0.1)
    assert beats() == after                            # nothing beats once the command is over


def test_a_command_starts_with_the_stale_marker_cleared_and_a_fresh_beat_before_its_pid_is_written():
    from airlock_sandbox import session
    run = session.RUN
    assert f"rm -f {session.STALE}" in run and f"touch {session.BEAT}" in run
    assert run.index(f"touch {session.BEAT}") < run.index(f"rm -f {session.STALE}") < run.index("echo $$")


def test_a_supervisor_that_cannot_be_started_is_an_error_and_the_sandbox_is_deleted(fake, tmp_path):
    from airlock_sandbox import session
    fake.codes["nohup"] = 1
    with pytest.raises(SandboxError, match="supervisor"):
        session.open_worker(repo=tmp_path / "repo", spec=tmp_path / "spec")
    assert fake.alive == set()


def test_a_bundle_is_cloned_in_the_build_sandbox(fake, tmp_path):
    assert validate(tmp_path, source=None, bundle=tmp_path / "c.bundle") == 0
    assert ("file", launcher.SOURCE_BUNDLE) in fake.log and ("push", "/sandbox/src") not in fake.log
    (cloned,) = [text for kind, text in (e for e in fake.log if e[0] == "exec") if "git clone" in text]
    assert launcher.BUILD_BRANCH in cloned


def test_a_commit_that_cannot_be_checked_out_in_the_sandbox_is_a_failed_build_with_a_log(fake, tmp_path):
    fake.codes["git clone"] = 128
    with pytest.raises(launcher.BuildFailed, match="could not be checked out"):
        validate(tmp_path, source=None, bundle=tmp_path / "c.bundle")
    said = (tmp_path / "result" / "build.log").read_bytes()
    assert said.startswith(b"outerr") and b"could not be checked out" in said
    assert not any(e[0] == "create" and e[1] == "airlock-test" for e in fake.log)


@pytest.mark.parametrize("over", [{"source": None}, {"bundle": "x"}])
def test_validation_needs_a_folder_or_a_bundle_and_not_both(fake, tmp_path, over):
    with pytest.raises(ValueError):
        validate(tmp_path, **{key: (tmp_path / value if value else None) for key, value in over.items()})


def test_an_archive_packed_larger_than_the_cap_in_bytes_is_a_failed_build_that_never_leaves_it(fake, tmp_path):
    fake.outputs["mktemp"] = PACKED % b"141 209715201"    # cut off by head -c at cap + 1, so tar saw a broken pipe
    with pytest.raises(launcher.BuildFailed, match="larger than 200 MB"):
        validate(tmp_path)
    assert not any(e[0] == "pull-capped" for e in fake.log)
    assert b"larger than 200 MB" in (tmp_path / "result" / "build.log").read_bytes()
    (packing,) = [text for kind, text in (e for e in fake.log if e[0] == "exec") if "mktemp" in text]
    assert packing.endswith(" 209715201")               # the byte limit the archive is written through: cap + 1


def test_an_archive_at_exactly_the_cap_is_taken(fake, tmp_path):
    fake.outputs["mktemp"] = PACKED % b"0 1048576"
    fake.built_bytes = 1024 * 1024
    assert validate(tmp_path, max_mb=1) == 0


def test_an_archive_that_grows_while_it_is_taken_out_is_a_failed_build(fake, tmp_path):
    fake.raise_on_pull_capped = launcher.openshell.OverLimit("more than 1048576 bytes")
    with pytest.raises(launcher.BuildFailed, match="grew past 1 MB"):
        validate(tmp_path, max_mb=1)
    assert not any(e[0] == "create" and e[1] == "airlock-test" for e in fake.log)


def test_an_archive_that_arrives_larger_than_the_cap_anyway_is_a_failed_build(fake, tmp_path):
    fake.built_bytes = 1024 * 1024 + 1
    with pytest.raises(launcher.BuildFailed, match="grew past 1 MB"):
        validate(tmp_path, max_mb=1)
    assert not any(e[0] == "create" and e[1] == "airlock-test" for e in fake.log)


def test_an_archive_that_arrives_a_different_size_from_the_one_packed_is_a_failed_build(fake, tmp_path):
    fake.built_bytes = 7                                   # packing said 10: cut short, or changed, on the way out
    with pytest.raises(launcher.BuildFailed, match="changed while it was taken out"):
        validate(tmp_path)
    assert not any(e[0] == "create" and e[1] == "airlock-test" for e in fake.log)


def test_output_tar_could_not_read_is_a_failed_build(fake, tmp_path):
    fake.outputs["mktemp"] = PACKED % b"2 10"
    with pytest.raises(launcher.BuildFailed, match="could not be packed"):
        validate(tmp_path)
    assert not any(e[0] == "pull-capped" for e in fake.log)


@pytest.mark.parametrize("printed", [b"/sandbox/.airlock-out 0 10\n", b"/tmp/x 0 10\n", b"", b"0 10\n"])
def test_packing_that_does_not_name_a_fresh_folder_is_not_trusted(fake, tmp_path, printed):
    fake.outputs["mktemp"] = printed
    with pytest.raises(launcher.BuildFailed, match="could not be packed"):
        validate(tmp_path)
    assert not any(e[0] == "pull-capped" for e in fake.log)


@pytest.mark.parametrize("step", ["pack", "pull"])
@pytest.mark.parametrize("ready", [True, False])
def test_a_failure_to_take_the_output_out_is_the_builds_while_the_sandbox_is_ready(fake, tmp_path, step, ready):
    fake.ready = ready
    if step == "pack":
        fake.codes["mktemp"] = 1
    else:
        fake.raise_on_pull_capped = SandboxError("expected one file")
    if ready:
        with pytest.raises(launcher.BuildFailed, match="could not be"):
            validate(tmp_path)
        assert b"could not be" in (tmp_path / "result" / "build.log").read_bytes()
    else:
        with pytest.raises(SandboxError, match="no longer Ready") as caught:
            validate(tmp_path)
        assert not isinstance(caught.value, launcher.BuildFailed)
    assert not any(e[0] == "create" and e[1] == "airlock-test" for e in fake.log)



def test_the_harness_is_always_told_to_seal_the_program_under_test(fake, tmp_path):
    fake.results["mutants.json"] = b"{}"
    assert validate(tmp_path, mutants=True) == 0
    runs = [entry[1] for entry in fake.log if entry[0] == "exec" and "airlock-harness" in entry[1]]
    assert len(runs) == 2 and all(" --seal" in text for text in runs)


def test_a_traced_run_plays_the_hidden_tests_sealed_and_judges_nothing(fake, tmp_path):
    wanted, tracer = tmp_path / "wanted.json", tmp_path / "own-tracer"
    wanted.write_text("{}")
    tracer.write_text("#!/bin/sh\n")
    fake.results = {"trace.json": b"{}", "scorecard.json": b"{}"}
    assert validate(tmp_path, wanted=wanted, tracer=tracer) == 0
    runs = [entry[1] for entry in fake.log if entry[0] == "exec" and "airlock-harness" in entry[1]]
    assert len(runs) == 1 and "airlock-harness trace --seal" in runs[0] and f"--tracer {launcher.TRACER}" in runs[0]
    assert (tmp_path / "result" / "trace.json").is_file() and not (tmp_path / "result" / "scorecard.json").exists()


def test_an_image_whose_harness_is_older_than_the_trace_says_so(fake, tmp_path):
    (tmp_path / "wanted.json").write_text("{}")
    fake.results = {}
    fake.stderr = b"airlock-harness: error: argument command: invalid choice: 'trace' (choose from 'run', 'stubs')\n"
    with pytest.raises(launcher.NoResults) as caught:
        validate(tmp_path, wanted=tmp_path / "wanted.json")
    assert caught.value.kind == "trace_unknown"


def test_the_test_sandbox_starts_from_its_own_image_when_one_is_given(fake, tmp_path):
    validate(tmp_path, image="airlock-layer:dev0", test_image="airlock-layer:run0")
    assert [each["image"] for each in fake.created] == ["airlock-layer:dev0", "airlock-layer:run0"]
    fake.created.clear()
    validate(tmp_path, image="airlock-layer:dev0")
    assert [each["image"] for each in fake.created] == ["airlock-layer:dev0", "airlock-layer:dev0"]


def parts(tmp_path, *names):
    return [launcher.Part(name=name, bundle=tmp_path / f"{name}.bundle", build_cmd="sh build.sh", built_dir="out",
                          image=f"airlock-layer:{name}", policy="version: 1\n# open\n" if name == "first" else None)
            for name in names]


def joint(tmp_path, *names, **over):
    args = dict(parts=parts(tmp_path, *names), holdouts=tmp_path / "holdouts", out=tmp_path / "result",
                test_image="airlock-layer:run")
    return launcher.validate_joint(**(args | over))


def test_each_part_is_built_in_its_own_sandbox_and_all_are_tested_in_one(fake, tmp_path):
    assert joint(tmp_path, "first", "second") == 0
    assert [(each["prefix"], each["image"]) for each in fake.created] == [
        ("airlock-build", "airlock-layer:first"), ("airlock-build", "airlock-layer:second"),
        ("airlock-test", "airlock-layer:run")]
    plain = (launcher.paths.POLICIES / "validator.yaml").read_text()
    assert [each["policy"] for each in fake.created] == ["version: 1\n# open\n", plain, plain]
    unpacks = [text for kind, *rest in fake.log if kind == "exec" for text in rest if "tar -xf" in text]
    assert len(unpacks) == 2 and "/sandbox/built/first" in unpacks[0] and "/sandbox/built/second" in unpacks[1]
    pushes = [entry for entry in fake.log if entry[0] == "push"]
    assert pushes == [("push", "/sandbox/holdouts")]
    assert fake.log.index(("push", "/sandbox/holdouts")) > max(
        index for index, entry in enumerate(fake.log) if entry[0] == "exec" and "tar -xf" in entry[1])
    assert (tmp_path / "result" / "build-first.log").is_file() and (tmp_path / "result" / "build-second.log").is_file()


def test_a_part_that_fails_to_build_stops_the_rest_and_no_test_sandbox_is_made(fake, tmp_path):
    fake.codes["sh build.sh"] = 1
    with pytest.raises(launcher.BuildFailed) as caught:
        joint(tmp_path, "first", "second")
    assert caught.value.part == "first"
    assert [each["prefix"] for each in fake.created] == ["airlock-build"] and fake.alive == set()


@pytest.mark.parametrize("names", [(), ("first", "first"), ("First",), ("a/b",), ("..",)])
def test_parts_need_distinct_plain_names(fake, tmp_path, names):
    with pytest.raises(ValueError):
        joint(tmp_path, *names)
    assert fake.created == []


def test_a_second_part_that_fails_to_build_is_named_and_both_build_sandboxes_are_gone(fake, tmp_path):
    first, second = parts(tmp_path, "first", "second")
    fake.codes["sh build-second.sh"] = 1
    with pytest.raises(launcher.BuildFailed) as caught:
        joint(tmp_path, parts=[first, launcher.Part(**{**second.__dict__, "build_cmd": "sh build-second.sh"})])
    assert caught.value.part == "second"
    assert [each["prefix"] for each in fake.created] == ["airlock-build", "airlock-build"] and fake.alive == set()


@pytest.mark.parametrize("blamed, spared", [("first", "second"), ("second", "first")])
def test_an_unpack_the_build_caused_is_blamed_on_its_own_part_in_its_own_log(fake, tmp_path, blamed, spared):
    fake.codes[f"/sandbox/built/{blamed}"] = 2
    fake.outputs[f"/sandbox/built/{blamed}"] = b""
    with pytest.raises(launcher.BuildFailed, match="could not be unpacked") as caught:
        joint(tmp_path, "first", "second")
    assert caught.value.part == blamed
    assert b"could not be unpacked" in (tmp_path / "result" / f"build-{blamed}.log").read_bytes()
    assert b"could not be unpacked" not in (tmp_path / "result" / f"build-{spared}.log").read_bytes()
    assert ("push", "/sandbox/holdouts") not in fake.log and fake.alive == set()
