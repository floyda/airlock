import os
import shutil
import subprocess
from contextlib import ExitStack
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
    execs = [e[1] for e in fake.log if e[0] == "exec" and "nohup" not in e[1]]   # leave out the supervisor's start
    assert len(execs) == 2 and execs[0].endswith("sh agent one") and execs[1].endswith("sh agent two")
    assert len([e for e in fake.log if e[0] == "exec" and "nohup" in e[1]]) == 1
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


@pytest.fixture
def here(tmp_path, monkeypatch):
    """A sandbox that is a folder on this machine: commands run with /sandbox standing for it, through the real
    copying code. Its repo is a git repository with one commit. The sandbox is Ready."""
    root = tmp_path / "sandbox"

    def local(text: str) -> str:
        return text.replace("/sandbox", str(root)) if text.startswith("/sandbox") else text

    def exec(name, argv, *, timeout=600):
        return subprocess.run([local(arg) for arg in argv], capture_output=True, timeout=timeout)

    def exec_to(name, argv, dest, *, limit, timeout=600):
        ran = subprocess.run([local(arg) for arg in argv], capture_output=True, timeout=timeout)
        if len(ran.stdout) > limit:
            dest.write(ran.stdout[:limit])
            raise session.openshell.OverLimit(f"the command wrote more than {limit} bytes")
        dest.write(ran.stdout)
        return subprocess.CompletedProcess(argv, ran.returncode, b"", ran.stderr)

    monkeypatch.setattr(session.openshell, "exec", exec)
    monkeypatch.setattr(session.openshell, "exec_to", exec_to)
    monkeypatch.setattr(session.openshell, "ready", lambda name: True)
    monkeypatch.setattr(session.openshell, "state_note", lambda name: "phase Error")
    monkeypatch.setattr(session.openshell, "download", lambda name, remote, dest: shutil.copy(local(remote), dest))
    repo = root / "repo"
    repo.mkdir(parents=True)
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                 ["config", "user.name", "t"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    return repo


def head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def commit(repo, name="a.txt", content="a", message="more"):
    (repo / name).write_text(content)
    subprocess.run(["git", "-C", str(repo), "add", name], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", message], check=True)


def test_the_commits_beyond_the_base_come_out_as_one_bundle_and_the_tree_stays_behind(here, tmp_path):
    base = head(here)
    commit(here)
    # A virtualenv's python is a link to an absolute path; a worker may make one, tracked or not.
    (here / ".venv" / "bin").mkdir(parents=True)
    (here / ".venv" / "bin" / "python3").symlink_to("/usr/bin/python3")
    sb = session.WorkerSession("sb", ExitStack(), "tok-12345")
    assert sb.pull_commits(tmp_path / "got.bundle", base) is None
    listed = subprocess.run(["git", "bundle", "list-heads", str(tmp_path / "got.bundle")], capture_output=True, text=True)
    assert listed.stdout == f"{head(here)} HEAD\n"
    assert [p.name for p in tmp_path.iterdir() if p.name != "sandbox"] == ["got.bundle"]


def test_a_head_that_brings_nothing_new_leaves_no_file(here, tmp_path):
    sb = session.WorkerSession("sb", ExitStack(), "")
    assert sb.pull_commits(tmp_path / "got.bundle", head(here)) is None
    assert not (tmp_path / "got.bundle").exists()


def test_commits_over_the_cap_are_the_workers_doing_and_leave_no_file(here, tmp_path, monkeypatch):
    base = head(here)
    commit(here, content=os.urandom(4000).hex())
    monkeypatch.setattr(session, "BUNDLE_MB", 0.001)
    sb = session.WorkerSession("sb", ExitStack(), "")
    assert sb.pull_commits(tmp_path / "got.bundle", base) == "the worker's commits come to more than 0.001 MB"
    assert not (tmp_path / "got.bundle").exists()


@pytest.mark.parametrize("ready", [True, False])
def test_commits_that_cannot_be_bundled_are_the_workers_doing_only_while_the_sandbox_is_ready(here, tmp_path, ready,
                                                                                            monkeypatch):
    base = head(here)
    commit(here)
    shutil.rmtree(here / ".git" / "objects")
    monkeypatch.setattr(session.openshell, "ready", lambda name: ready)
    sb = session.WorkerSession("sb", ExitStack(), "")
    if ready:
        assert sb.pull_commits(tmp_path / "got.bundle", base) == "the worker's commits could not be bundled"
    else:
        with pytest.raises(SandboxError, match="no longer Ready"):
            sb.pull_commits(tmp_path / "got.bundle", base)
    assert not (tmp_path / "got.bundle").exists()


def test_the_base_must_be_a_commit_id_and_the_destination_must_not_exist(here, tmp_path):
    sb = session.WorkerSession("sb", ExitStack(), "")
    with pytest.raises(ValueError, match="not a commit id"):
        sb.pull_commits(tmp_path / "got.bundle", "HEAD; touch x")
    (tmp_path / "got.bundle").write_bytes(b"")
    with pytest.raises(ValueError, match="already exists"):
        sb.pull_commits(tmp_path / "got.bundle", head(here))


@pytest.mark.git
def test_the_scan_of_fetched_commits_is_the_credentials_and_none_without_one(here, tmp_path):
    base = head(here)
    commit(here, message="tok-12345")
    assert session.WorkerSession("sb", ExitStack(), "tok-12345").scan(here, base, head(here)) == "the token is in a git object"
    assert session.WorkerSession("sb", ExitStack(), "").scan(here, base, head(here)) is None


def test_opening_starts_a_supervisor_with_the_heartbeat_limit(fake, tmp_path):
    sb = open_worker(tmp_path, stale_after=45)
    started = [text for kind, text in (e for e in fake.log if e[0] == "exec") if "nohup" in text]
    assert len(started) == 1 and session.BEAT in started[0] and " 45 " in started[0] and session.STALE in started[0]
    sb.close()


def test_a_beat_touches_the_heartbeat_file_and_a_lost_sandbox_is_an_error(fake, tmp_path):
    sb = open_worker(tmp_path)
    assert sb.beat() is True
    assert ("exec", session.beat_command()) in fake.log
    fake.raise_on_exec = True
    with pytest.raises(SandboxError):
        sb.beat()
    fake.raise_on_exec = False
    fake.codes[session.BEAT] = 1
    with pytest.raises(SandboxError):
        sb.beat()


def test_the_supervisor_s_pid_is_kept_where_a_beat_looks_for_it(fake, tmp_path):
    sb = open_worker(tmp_path)
    (started,) = [text for kind, text in (e for e in fake.log if e[0] == "exec") if "nohup" in text]
    assert "echo $!" in started and session.SUPERVISOR in started
    sb.close()


def test_a_beat_says_when_the_supervisor_is_gone(here, tmp_path):
    """Run for real, with /tmp standing in the sandbox's place: a live supervisor, then a killed one."""
    beat, pid_file = tmp_path / "beat", tmp_path / "supervisor.pid"
    sb = session.WorkerSession("sb", ExitStack(), "")
    alive = subprocess.Popen(["sleep", "30"])
    try:
        pid_file.write_text(f"{alive.pid}\n")
        ran = subprocess.run(["sh", "-c", session.BEATING, "sh", str(beat), str(pid_file)])
        assert ran.returncode == 0 and beat.exists()
    finally:
        alive.kill()
        alive.wait()
    ran = subprocess.run(["sh", "-c", session.BEATING, "sh", str(beat), str(pid_file)])
    assert ran.returncode == session.SUPERVISOR_GONE
    pid_file.write_text("not a pid\n")
    assert subprocess.run(["sh", "-c", session.BEATING, "sh", str(beat), str(pid_file)]).returncode == session.SUPERVISOR_GONE
    pid_file.unlink()
    assert subprocess.run(["sh", "-c", session.BEATING, "sh", str(beat), str(pid_file)]).returncode == session.SUPERVISOR_GONE


def test_a_beat_that_finds_no_supervisor_returns_false_and_does_not_raise(fake, tmp_path):
    sb = open_worker(tmp_path)
    fake.codes[session.BEAT] = session.SUPERVISOR_GONE
    assert sb.beat() is False
    sb.close()


def test_stale_is_what_the_supervisor_left_and_false_when_it_cannot_be_asked(fake, tmp_path):
    sb = open_worker(tmp_path)
    assert sb.stale() is True                      # `test -e` exits 0: the marker is there
    fake.codes["test -e"] = 1
    assert sb.stale() is False
    fake.raise_on_exec = True
    assert sb.stale() is False


def test_kill_deletes_the_sandbox_now_and_closing_afterwards_is_harmless(fake, tmp_path):
    sb = open_worker(tmp_path)
    sb.kill()
    assert ("kill", sb.name) in fake.log and sb.name not in fake.alive
    sb.close()


def test_a_bundle_is_cloned_inside_the_sandbox_and_nothing_is_unpacked_from_the_host(fake, tmp_path):
    sb = session.open_worker(bundle=tmp_path / "work.bundle", branch="ticket/T-001-1",
                             identity=("airlock worker", "w@example.invalid"), spec=tmp_path / "spec")
    moved = [e for e in fake.log if e[0] in ("file", "push")]
    assert moved == [("file", session.BUNDLE), ("push", "/sandbox/spec")]
    (cloned,) = [text for kind, text in (e for e in fake.log if e[0] == "exec") if "git clone" in text]
    assert "ticket/T-001-1" in cloned and "airlock worker" in cloned and "w@example.invalid" in cloned
    sb.close()


@pytest.mark.parametrize("given", [{}, {"repo": "r", "bundle": "b", "branch": "x", "identity": ("n", "e")},
                                   {"bundle": "b"}, {"bundle": "b", "branch": "x"}])
def test_a_worker_needs_a_folder_or_a_whole_bundle_and_not_both(fake, tmp_path, given):
    with pytest.raises(ValueError):
        session.open_worker(spec=tmp_path / "spec", **{key: (tmp_path / value if key in ("repo", "bundle") else value)
                                                       for key, value in given.items()})
    assert fake.alive == set() and not any(e[0] == "create" for e in fake.log)


def test_a_clone_that_fails_in_the_sandbox_deletes_it(fake, tmp_path):
    fake.codes["git clone"] = 128
    with pytest.raises(SandboxError, match="could not be cloned"):
        session.open_worker(bundle=tmp_path / "b", branch="x", identity=("n", "e"), spec=tmp_path / "spec")
    assert fake.alive == set()


def test_a_policy_given_as_text_is_the_one_the_sandbox_is_created_with(fake, tmp_path, monkeypatch):
    seen: list[str] = []
    real = fake.sandbox

    def sandbox(prefix, *, policy, **rest):
        seen.append(Path(policy).read_text())
        return real(prefix, policy=policy, **rest)

    monkeypatch.setattr(session.openshell, "sandbox", sandbox)
    sb = open_worker(tmp_path, policy="version: 1\n# a test's own policy\n")
    assert seen == ["version: 1\n# a test's own policy\n"]
    sb.close()


def files_of(repo, commit="HEAD"):
    listed = subprocess.run(["git", "-C", str(repo), "show", "--name-only", "--format=%s", commit], check=True,
                            capture_output=True, text=True).stdout.split("\n")
    return listed[0], sorted(each for each in listed[1:] if each)


@pytest.mark.git
def test_what_a_stopped_worker_had_not_committed_becomes_one_last_commit_without_ignored_files(here):
    commit(here, "a.txt")
    commit(here, ".gitignore", "*.log\n")
    (here / "a.txt").write_text("changed")
    (here / "new").mkdir()
    (here / "new" / "b.txt").write_text("b")
    (here / "build.log").write_text("noise")
    before = head(here)
    sb = session.WorkerSession("sb", ExitStack(), "")
    assert sb.commit_rest() is True
    assert files_of(here) == ("Unfinished work", ["a.txt", "new/b.txt"])
    assert head(here) != before and subprocess.run(["git", "-C", str(here), "rev-parse", "HEAD^"], check=True,
                                                   capture_output=True, text=True).stdout.strip() == before


@pytest.mark.git
def test_with_nothing_left_uncommitted_there_is_no_unfinished_commit(here):
    before = head(here)
    assert session.WorkerSession("sb", ExitStack(), "").commit_rest() is False
    assert head(here) == before


@pytest.mark.git
def test_a_git_lock_left_by_the_stopped_worker_does_not_lose_the_work(here):
    (here / "a.txt").write_text("a")
    for lock in ("index.lock", "HEAD.lock", "refs/heads/main.lock"):
        (here / ".git" / lock).write_text("")
    assert session.WorkerSession("sb", ExitStack(), "").commit_rest() is True
    assert files_of(here) == ("Unfinished work", ["a.txt"])


@pytest.mark.git
def test_the_projects_hooks_are_not_run_for_the_unfinished_commit(here):
    for hook in ("pre-commit", "commit-msg", "prepare-commit-msg", "post-commit"):
        (here / ".git" / "hooks" / hook).write_text("#!/bin/sh\ntouch hook-ran\nexit 1\n")
        (here / ".git" / "hooks" / hook).chmod(0o755)
    (here / "a.txt").write_text("a")
    assert session.WorkerSession("sb", ExitStack(), "").commit_rest() is True
    assert not (here / "hook-ran").exists()


@pytest.mark.git
def test_a_sandbox_that_does_not_answer_is_an_error_and_not_an_empty_commit(here, monkeypatch):
    def gone(*args, **kwargs):
        raise SandboxError("the sandbox tok-12345 is gone")
    monkeypatch.setattr(session.openshell, "exec", gone)
    with pytest.raises(SandboxError) as raised:
        session.WorkerSession("sb", ExitStack(), "tok-12345").commit_rest()
    assert "tok-12345" not in str(raised.value)
