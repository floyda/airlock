"""A held-open worker sandbox, for real."""
import subprocess

import pytest

from airlock_sandbox import openshell, session

pytestmark = pytest.mark.sandbox


@pytest.fixture
def project(tmp_path):
    repo, spec = tmp_path / "repo", tmp_path / "spec"
    repo.mkdir()
    spec.mkdir()
    (spec / "SPEC.md").write_text("spec\n")
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                 ["config", "user.name", "t"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    return repo, spec


def test_a_session_runs_commands_in_turn_and_hands_back_the_commit(project, tmp_path):
    repo, spec = project
    with session.open_worker(repo=repo, spec=spec) as sb:
        first = sb.run(["sh", "-c", "echo one > a.txt && git add a.txt && git commit -q -m one && pwd"])
        lines: list[bytes] = []
        second = sb.run(["sh", "-c", "cat a.txt; ls /sandbox/spec"], on_line=lines.append)
        assert sb.state() == ""
        assert sb.pull_repo(tmp_path / "got") is None
        name = sb.name
    assert first.exit_code == 0 and first.stdout == b"/sandbox/repo\n"
    assert second.exit_code == 0 and lines == [b"one\n", b"SPEC.md\n"]
    log = subprocess.run(["git", "-C", str(tmp_path / "got"), "log", "--format=%s"], capture_output=True, text=True)
    assert log.stdout.split() == ["one", "start"]
    assert name not in openshell.names()


def test_a_command_past_its_limit_leaves_nothing_running_and_the_sandbox_usable(project):
    repo, spec = project
    with session.open_worker(repo=repo, spec=spec) as sb:
        ran = sb.run(["sh", "-c", "sh -c 'sleep 301' & sleep 302"], timeout=5)
        left = openshell.exec(sb.name, ["pgrep", "-f", "sleep 30"])
        after = sb.run(["echo", "still here"])
    assert ran.timed_out is True
    assert left.stdout == b""
    assert after.exit_code == 0 and after.stdout == b"still here\n"


def test_a_worker_whose_heartbeat_stops_is_ended_inside_the_sandbox(project):
    import time
    repo, spec = project
    with session.open_worker(repo=repo, spec=spec, stale_after=15) as sb:
        started = time.monotonic()
        ran = sb.run(["sh", "-c", "sleep 300 & sleep 301"], timeout=120)     # no beat is ever sent
        took = time.monotonic() - started
        left = openshell.exec(sb.name, ["pgrep", "-f", "sleep 30"])
        assert sb.stale() is True and sb.state() == ""                       # the worker is gone; the sandbox is not
    assert ran.timed_out is False and ran.exit_code not in (0, None) and took < 60
    assert left.stdout.strip() == b""


def test_a_worker_whose_heartbeat_keeps_coming_is_left_alone(project):
    import threading
    repo, spec = project
    with session.open_worker(repo=repo, spec=spec, stale_after=15) as sb:
        done = threading.Event()

        def keep_beating():
            while not done.wait(5):
                sb.beat()

        beater = threading.Thread(target=keep_beating, daemon=True)
        beater.start()
        try:
            ran = sb.run(["sh", "-c", "sleep 40; echo finished"], timeout=120)
        finally:
            done.set()
            beater.join(30)
        assert sb.stale() is False
    assert ran.exit_code == 0 and ran.stdout == b"finished\n"


def test_kill_takes_the_sandbox_away_under_a_running_command(project):
    import threading, time
    repo, spec = project
    sb = session.open_worker(repo=repo, spec=spec)
    try:
        threading.Timer(5, sb.kill).start()
        started = time.monotonic()
        try:
            ran = sb.run(["sleep", "300"], timeout=120)
            ended = ran.exit_code
        except session.SandboxError:
            ended = "lost"
        assert time.monotonic() - started < 60 and ended != 0
        assert sb.name not in openshell.names()
    finally:
        sb.close()


def test_a_worker_idle_past_the_limit_is_neither_stale_nor_killed_by_its_next_command(project):
    import time
    repo, spec = project
    with session.open_worker(repo=repo, spec=spec, stale_after=15) as sb:
        time.sleep(30)                                   # idle: the supervisor goes stale and leaves its marker
        assert sb.stale() is True
        ran = sb.run(["sh", "-c", "sleep 12; echo finished"], timeout=120)
        assert sb.stale() is False
    assert ran.exit_code == 0 and ran.stdout == b"finished\n"


def test_a_worker_cannot_see_the_harness_and_python_still_runs(project):
    repo, spec = project
    with session.open_worker(repo=repo, spec=spec) as sb:
        ran = sb.run(["sh", "-c",
                      "ls /opt/airlock >/dev/null 2>&1; echo list=$?; "
                      "cat /opt/airlock/src/harness/pyproject.toml >/dev/null 2>&1; echo read=$?; "
                      "cat /opt/airlock/venv/bin/airlock-harness >/dev/null 2>&1; echo venv=$?; "
                      "airlock-harness --version >/dev/null 2>&1; echo run=$?; "
                      "python3 -c 'import json, sqlite3, ssl; print(\"python ok\")'; git --version | cut -c1-11"])
    lines = ran.stdout.decode().split("\n")
    assert lines[:4] != ["list=0", "read=0", "venv=0", "run=0"]
    assert all(not line.endswith("=0") for line in lines[:4]), lines
    assert lines[4:6] == ["python ok", "git version"]


def test_a_worker_gets_its_repo_by_cloning_a_bundle_in_the_sandbox(project, tmp_path):
    repo, spec = project
    subprocess.run(["git", "-C", str(repo), "branch", "ticket/T-9"], check=True)
    subprocess.run(["git", "-C", str(repo), "bundle", "create", "-q", str(tmp_path / "w.bundle"), "refs/heads/ticket/T-9"], check=True)
    with session.open_worker(bundle=tmp_path / "w.bundle", branch="ticket/T-9", identity=("a worker", "w@example.invalid"),
                             spec=spec) as sb:
        ran = sb.run(["sh", "-c", "git branch --show-current; git remote; git config user.email; git log --format=%s; "
                                  "echo x > f && git add f && git commit -q -m more && git log --format=%an -1; ls /tmp/*.bundle 2>/dev/null | wc -l"])
        base = subprocess.run(["git", "-C", str(repo), "rev-parse", "ticket/T-9"], capture_output=True, text=True).stdout.strip()
        assert sb.pull_commits(tmp_path / "got.bundle", base) is None
    assert ran.stdout.decode().split("\n")[:5] == ["ticket/T-9", "w@example.invalid", "start", "a worker", "0"]
    (listed,) = subprocess.run(["git", "bundle", "list-heads", str(tmp_path / "got.bundle")], capture_output=True,
                               text=True).stdout.splitlines()
    assert listed.endswith(" HEAD")


def test_an_armed_worker_repo_sends_out_only_a_bundle_and_nothing_runs_on_the_host(project, tmp_path):
    """The reviewer's probe, made in the sandbox by the worker: a promisor remote whose upload-pack is a command,
    the partial-clone extension and a damaged object. Only the bundle comes out; the host never sees the rest.
    Each check can fail: the probe is shown live inside the sandbox, the commit carries a stand-in secret that the
    host's scan must find, and the host's own marker must stay absent.

    The damaged object is added after the bundle is taken. Made beside it, git bundle create could refuse for
    git's own reasons and the test would fail for its fixture. Its timing changes nothing the host sees: only
    the bundle leaves the sandbox, and the settings that name the command are in place when it is made."""
    from contextlib import ExitStack
    repo, spec = project
    marker = tmp_path / "PWNED"
    base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    with session.open_worker(repo=repo, spec=spec, credential=None) as sb:
        ran = sb.run(["sh", "-c", "echo x > f && git add f && git commit -q -m 'more tok-STAND-IN' "
                                  "&& git config core.repositoryformatversion 1 && git config extensions.partialClone origin "
                                  "&& git config remote.origin.url /nowhere && git config remote.origin.promisor true "
                                  f"&& git config remote.origin.uploadpack 'touch /tmp/fired; touch {marker};'"])
        assert ran.exit_code == 0, ran.stderr
        assert sb.pull_commits(tmp_path / "got.bundle", base) is None
        # The probe is live: with the damaged object in place, git run in the worker's repository, as the host
        # once did, fires it (in the sandbox).
        fired = sb.run(["sh", "-c", "mkdir -p .git/objects/ab && : > .git/objects/ab/" + "c" * 38 + " && "
                                    "git cat-file --batch-all-objects --batch >/dev/null 2>&1; test -e /tmp/fired && echo fired"])
        assert fired.stdout == b"fired\n", fired.stderr
        tip = subprocess.run(["git", "bundle", "list-heads", str(tmp_path / "got.bundle")], capture_output=True,
                             text=True).stdout.split()[0]
        clone = tmp_path / "clone.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(repo), str(clone)], check=True)
        subprocess.run(["git", "-C", str(clone), "fetch", "-q", str(tmp_path / "got.bundle"), "HEAD"], check=True)
        # The host's scan of what came out, as a lane with a credential runs it: the stand-in secret is found.
        assert session.WorkerSession(sb.name, ExitStack(), "tok-STAND-IN").scan(clone, base, tip) == \
            "the token is in a git object"
        assert session.WorkerSession(sb.name, ExitStack(), "tok-NOT-THERE").scan(clone, base, tip) is None
    assert sorted(p.name for p in tmp_path.iterdir() if p.name not in ("repo", "spec")) == ["clone.git", "got.bundle"]
    assert not marker.exists()
