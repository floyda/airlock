"""pipelines: gate on GitHub: the calls the pipeline stage makes. Each is asked once, and raises Unreachable when
GitHub cannot be asked or its answer read; the stage turns that into a stop for a person."""
import ast
import json
import os
from pathlib import Path

import pytest

from airlock_engine import forge
from airlock_engine.forge import Job, Run

COMMIT = "a" * 40
OTHER = "b" * 40
RUNS = f"repos/o/r/actions/runs?head_sha={COMMIT}&branch=ticket%2FT-001-1&event=push&per_page=100"


def run(id, *, sha=COMMIT, branch="ticket/T-001-1", event="push", name="lint", status="queued", conclusion=None):
    return {"id": id, "name": name, "head_sha": sha, "head_branch": branch, "event": event, "status": status,
            "conclusion": conclusion, "display_title": "a worker's commit message", "path": ".github/workflows/x.yml"}


def job(id, *, name="check", conclusion="failure", steps=()):
    return {"id": id, "name": name, "status": "completed", "conclusion": conclusion, "workflow_name": "not this one",
            "steps": [{"number": n, "name": step, "conclusion": said} for n, (step, said) in enumerate(steps, 1)]}


def hub(monkeypatch, answers: dict):
    """A GitHub forge whose `gh api` answers are scripted by address: a value to give as JSON, or an exception."""
    made = forge.GitHub(sleep=lambda seconds: None)
    asked: list[tuple] = []

    def gh_bytes(*args):
        asked.append(args)
        assert args[0] == "api", args
        answer = answers[args[-1]]
        if isinstance(answer, BaseException):
            raise answer
        return answer if isinstance(answer, bytes) else json.dumps(answer).encode()

    monkeypatch.setattr(made, "_gh_bytes", gh_bytes)
    return made, asked


def refused(code: int) -> forge.Unreachable:
    return forge.Unreachable(f"gh api repos/o/r/actions/runs failed: gh: Something (HTTP {code})")


def test_a_commits_push_runs_on_the_tickets_branch_are_listed_with_their_workflow(monkeypatch):
    made, asked = hub(monkeypatch, {RUNS: {"total_count": 2, "workflow_runs": [run(11, name="lint"),
                                                                             run(12, name="tests")]}})
    assert made.push_runs("o/r", "ticket/T-001-1", COMMIT) == [Run(11, "lint"), Run(12, "tests")]
    assert asked == [("api", RUNS)]


@pytest.mark.parametrize("other", [{"sha": OTHER}, {"branch": "main"}, {"event": "pull_request"},
                                   {"event": "workflow_dispatch"}])
def test_runs_for_another_commit_branch_or_event_are_left_out(monkeypatch, other):
    made, _ = hub(monkeypatch, {RUNS: {"total_count": 2, "workflow_runs": [run(11), run(12, **other)]}})
    assert made.push_runs("o/r", "ticket/T-001-1", COMMIT) == [Run(11, "lint")]


def test_a_runs_workflow_is_its_workflows_name_never_the_title_a_commit_message_can_set(monkeypatch):
    made, _ = hub(monkeypatch, {RUNS: {"total_count": 1, "workflow_runs": [run(11, name="")]}})
    # No name: the workflow file's own name stands in; a run's display title is never taken.
    assert made.push_runs("o/r", "ticket/T-001-1", COMMIT) == [Run(11, "x.yml")]


@pytest.mark.parametrize("answer", [b"not json", {"workflow_runs": "nope"}, {"workflow_runs": [{"id": "11"}]},
                                    {"total_count": 101, "workflow_runs": [run(n) for n in range(1, 101)]}])
def test_push_runs_that_cannot_be_read_or_are_too_many_are_unreachable(monkeypatch, answer):
    made, _ = hub(monkeypatch, {RUNS: answer})
    with pytest.raises(forge.Unreachable) as caught:
        made.push_runs("o/r", "ticket/T-001-1", COMMIT)
    assert isinstance(caught.value, forge.TooMany) == (isinstance(answer, dict) and answer.get("total_count") == 101)


@pytest.mark.parametrize("status, conclusion, state", [
    ("queued", None, "running"), ("in_progress", None, "running"), ("waiting", None, "running"),
    ("requested", None, "running"), ("pending", None, "running"),
    ("completed", "success", "success"), ("completed", "neutral", "success"),
    ("completed", "failure", "failed"), ("completed", "timed_out", "failed"),
    ("completed", "cancelled", "cancelled"), ("completed", "skipped", "skipped"),
    ("completed", "action_required", "action_required"), ("completed", "startup_failure", "startup_failure"),
    ("completed", "stale", "stale"),
])
def test_a_runs_state_is_read_against_a_fixed_list(monkeypatch, status, conclusion, state):
    made, asked = hub(monkeypatch, {"repos/o/r/actions/runs/11": run(11, status=status, conclusion=conclusion)})
    assert made.run_state("o/r", 11, COMMIT) == state
    assert asked == [("api", "repos/o/r/actions/runs/11")]


def test_a_run_github_no_longer_has_is_gone(monkeypatch):
    made, _ = hub(monkeypatch, {"repos/o/r/actions/runs/11": refused(404)})
    assert made.run_state("o/r", 11, COMMIT) == "gone"


@pytest.mark.parametrize("answer", [run(11, status="completed", conclusion="something new"),
                                    run(11, status="paused"), run(11, sha=OTHER, status="completed",
                                                                  conclusion="success"), b"{"])
def test_a_runs_state_that_cannot_be_read_or_is_another_commits_is_unreachable(monkeypatch, answer):
    made, _ = hub(monkeypatch, {"repos/o/r/actions/runs/11": answer})
    with pytest.raises(forge.Unreachable):
        made.run_state("o/r", 11, COMMIT)


@pytest.mark.parametrize("code", [401, 403, 429])
def test_a_refused_login_or_permission_is_unreachable_and_names_actions_read(monkeypatch, code):
    made, _ = hub(monkeypatch, {RUNS: refused(code), "repos/o/r/actions/runs/11": refused(code)})
    for call in (lambda: made.push_runs("o/r", "ticket/T-001-1", COMMIT), lambda: made.run_state("o/r", 11, COMMIT)):
        with pytest.raises(forge.Unreachable, match="Actions: read"):
            call()


def jobs_page(run_id: int, page: int) -> str:
    return f"repos/o/r/actions/runs/{run_id}/jobs?filter=latest&per_page=100&page={page}"


def test_only_failed_jobs_are_listed_with_their_workflow_and_first_failed_step(monkeypatch):
    listed = [job(31, name="ruff", steps=[("Set up job", "success"), ("Lint", "failure"), ("Post", "failure")]),
              job(32, name="ok", conclusion="success"), job(33, name="slow", conclusion="timed_out", steps=[]),
              job(34, name="never", conclusion="skipped"), job(35, name="stopped", conclusion="cancelled")]
    made, asked = hub(monkeypatch, {jobs_page(11, 1): {"total_count": 5, "jobs": listed}})
    assert made.run_jobs_failed("o/r", Run(11, "lint")) == [Job(31, "ruff", "lint", "Lint"),
                                                           Job(33, "slow", "lint", None)]
    assert asked == [("api", jobs_page(11, 1))]


def test_failed_jobs_are_read_page_by_page_and_more_than_ten_pages_is_unreachable(monkeypatch):
    full = [job(n) for n in range(1, 101)]
    made, asked = hub(monkeypatch, {jobs_page(11, 1): {"jobs": full}, jobs_page(11, 2): {"jobs": [job(101)]}})
    assert [each.id for each in made.run_jobs_failed("o/r", Run(11, "lint"))] == list(range(1, 102))
    assert len(asked) == 2
    made, asked = hub(monkeypatch, {jobs_page(11, page): {"jobs": full} for page in range(1, 12)})
    with pytest.raises(forge.Unreachable, match="1000"):
        made.run_jobs_failed("o/r", Run(11, "lint"))
    assert len(asked) == 10


@pytest.mark.parametrize("answer", [b"[]", {"jobs": [{"id": 1, "name": 3, "conclusion": "failure"}]},
                                    {"jobs": [{"id": True, "name": "x", "conclusion": "failure"}]}])
def test_failed_jobs_that_cannot_be_read_are_unreachable(monkeypatch, answer):
    made, _ = hub(monkeypatch, {jobs_page(11, 1): answer})
    with pytest.raises(forge.Unreachable):
        made.run_jobs_failed("o/r", Run(11, "lint"))


@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    """A shell script named `gh` first on PATH, which appends its arguments to gh.log."""
    def install(script: str) -> Path:
        path = tmp_path / "bin" / "gh"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path / 'gh.log'}\n" + script)
        path.chmod(0o755)
        monkeypatch.setenv("PATH", f"{path.parent}{os.pathsep}{os.environ['PATH']}")
        return tmp_path / "gh.log"
    return install


def test_a_job_log_is_read_as_bytes_and_only_its_tail_is_kept(fake_gh, tmp_path):
    (tmp_path / "log").write_bytes(b"2026-12-12T00:00:00.0000000Z first\xff\n" + b"x" * 5000 + b"\nlast line\n")
    log = fake_gh(f"""case "$3" in "repos/o/r/actions/jobs/31/logs") cat {tmp_path / 'log'};; *) exit 1;; esac\n""")
    made = forge.GitHub(sleep=lambda seconds: None)
    tail, whole = made.job_log("o/r", 31, 100)
    assert len(tail) == 100 and tail.endswith(b"x\nlast line\n") and not whole
    tail, whole = made.job_log("o/r", 31, 10_000)
    assert tail.startswith(b"2026-12-12T00:00:00.0000000Z first\xff\n") and whole
    assert log.read_text().splitlines() == ["api --allow-escape-sequences repos/o/r/actions/jobs/31/logs"] * 2


def test_a_log_with_colour_codes_is_asked_for_with_escapes_allowed_and_kept_as_bytes(fake_gh, tmp_path):
    # A newer gh refuses to print an answer holding terminal escapes unless told it may; crossing cleans them out.
    (tmp_path / "log").write_bytes(b"\x1b[1msrc/convert.py\x1b[0m:1:1: D100 Missing docstring\n")
    fake_gh(f"""[ "$2" = --allow-escape-sequences ] || {{ echo 'the response contains terminal escape sequences' >&2; exit 1; }}
cat {tmp_path / 'log'}\n""")
    tail, whole = forge.GitHub(sleep=lambda seconds: None).job_log("o/r", 31, 10_000)
    assert tail == (tmp_path / "log").read_bytes() and whole


def test_an_older_gh_without_the_escapes_switch_is_asked_again_without_it(fake_gh, tmp_path):
    (tmp_path / "log").write_bytes(b"\x1b[31mred\x1b[0m\n")
    log = fake_gh(f"""if [ "$2" = --allow-escape-sequences ]; then echo 'unknown flag: --allow-escape-sequences' >&2; exit 1; fi
cat {tmp_path / 'log'}\n""")
    tail, whole = forge.GitHub(sleep=lambda seconds: None).job_log("o/r", 31, 10_000)
    assert tail == b"\x1b[31mred\x1b[0m\n" and whole
    assert log.read_text().splitlines() == ["api --allow-escape-sequences repos/o/r/actions/jobs/31/logs",
                                            "api repos/o/r/actions/jobs/31/logs"]


def test_a_job_log_longer_than_its_limit_is_unreadable_and_not_kept(fake_gh, monkeypatch):
    fake_gh("""head -c 3000000 /dev/zero\n""")
    monkeypatch.setattr(forge, "LOG_MAX", 1_000_000)
    assert forge.LOG_MAX == 1_000_000
    with pytest.raises(forge.Unreachable, match="longer than"):
        forge.GitHub(sleep=lambda seconds: None).job_log("o/r", 31, 100)


def test_the_most_read_of_any_job_log_is_64_mb():
    assert forge.LOG_MAX == 64 * 1024 * 1024


def test_a_job_log_gh_cannot_give_is_unreachable(fake_gh):
    fake_gh("""echo 'gh: Forbidden (HTTP 403)' >&2; exit 1\n""")
    with pytest.raises(forge.Unreachable, match="Actions: read"):
        forge.GitHub(sleep=lambda seconds: None).job_log("o/r", 31, 100)


def test_a_job_log_that_runs_past_its_limit_is_unreachable(fake_gh):
    fake_gh("""sleep 5\n""")
    with pytest.raises(forge.Unreachable, match="timed out"):
        forge.GitHub(sleep=lambda seconds: None, timeout=0.3).job_log("o/r", 31, 100)


def test_no_run_log_archive_artifact_annotation_or_check_run_is_ever_asked_for():
    tree = ast.parse(Path(forge.__file__).read_text())
    # A run's logs come as one zip the host would have to unpack: only a job's own log, one text file, is read.
    # Artifacts are files a worker's code made; annotations and check runs are text the gate does not take.
    rendered = [ast.unparse(node) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr)]
    rendered += [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)
                 and "/" in node.value]
    assert any("actions/jobs/" in each and "/logs" in each for each in rendered)
    assert not any("actions/runs/" in each and "/logs" in each for each in rendered)
    for word in ("attempts/", "artifacts", "annotations", "check-runs", "check-suites"):
        assert not any(word in each for each in rendered), word


@pytest.mark.parametrize("url, ok", [
    ("https://github.com/o/r/actions/runs/11", True),
    ("https://github.com/o/r/actions/runs/0", False),
    ("https://github.com/o/other/actions/runs/11", False),
    ("https://github.com/o/r/actions/runs/11/job/3", False),
    ("http://github.com/o/r/actions/runs/11", False),
    (None, False),
])
def test_only_an_address_airlock_makes_for_the_repos_runs_is_taken_for_one(url, ok):
    assert forge.GitHub().pipeline_address("o/r", url) is ok


def test_a_runs_address_is_airlocks_own_built_from_its_id():
    assert forge.GitHub().pipeline_url("o/r", 11) == "https://github.com/o/r/actions/runs/11"
