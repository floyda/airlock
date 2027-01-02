import json
import os
import subprocess
from pathlib import Path

import pytest

from airlock_engine import forge, gitio, lanes
from airlock_engine.faults import RESPONSES, Fault
from engine_helpers import git


@pytest.fixture
def slept():
    return []


@pytest.fixture
def local(slept):
    return forge.Local(sleep=slept.append)


def commit_on(clone: Path, tmp_path: Path, branch: str, name: str = "work") -> str:
    """A new commit on top of main, set as the branch in the clone."""
    git(tmp_path, "clone", "-q", "--no-local", "--single-branch", "--branch", "main", str(clone), str(tmp_path / name))
    git(tmp_path / name, "config", "user.name", "w")
    git(tmp_path / name, "config", "user.email", "w@example.invalid")
    (tmp_path / name / f"{name}.txt").write_text(name)
    git(tmp_path / name, "add", ".")
    git(tmp_path / name, "commit", "-q", "-m", name)
    gitio.git("fetch", "--quiet", str(tmp_path / name), "HEAD", cwd=clone)
    commit = gitio.rev(clone, "FETCH_HEAD")
    gitio.set_branch(clone, branch, commit)
    return commit


def test_every_fault_kind_has_one_fixed_response():
    assert {kind: (r.action, r.limit) for kind, r in RESPONSES.items()} == {
        "worker_lost": ("fresh_worker", 2), "worker_crashed": ("fresh_worker", 2), "sandbox_failed": ("retry", 2),
        "forge_unreachable": ("stop", 0), "login_rejected": ("stop", 0),
        "push_refused": ("stop", 0), "usage_limit": ("stop", 0),
        "model_refused": ("stop", 0), "review_refused": ("fail", 0),
        "holdouts_faulty": ("stop", 0), "secret_in_repo": ("stop", 0), "misconfigured": ("stop", 0),
        "pipeline_unfinished": ("stop", 0), "scenarios_invalid": ("fail", 0), "scenarios_weak": ("fail", 0), "map_wrong": ("fail", 0),
        "carried_suspect": ("stop", 0),
        "budget_spent": ("fail", 0), "over_budget": ("fail", 0), "meter_unreachable": ("stop", 0),
        "model_unreachable": ("stop", 0), "connection_lost": ("stop", 0), "reader_failed": ("retry", 1), "writer_failed": ("retry", 1),
        "daily_limit": ("stop", 0), "meter_fault": ("stop", 0),
    }
    fault = Fault("usage_limit", "resets at noon")
    assert (fault.kind, fault.detail, str(fault)) == ("usage_limit", "resets at noon", "usage_limit: resets at noon")


def test_a_clone_is_bare_and_reports_the_base_commit(local, project, tmp_path):
    origin = str(project / "origin.git")
    base = local.clone(origin, "main", tmp_path / "clone.git")
    assert base == git(project / "origin.git", "rev-parse", "main")
    assert git(tmp_path / "clone.git", "rev-parse", "--is-bare-repository") == "true"
    (tmp_path / "clone.git" / "stale").write_text("x")
    local.clone(origin, "main", tmp_path / "clone.git")
    assert not (tmp_path / "clone.git" / "stale").exists()


def test_a_base_branch_that_is_not_there_is_a_misconfiguration(local, project, tmp_path):
    with pytest.raises(Fault) as caught:
        local.clone(str(project / "origin.git"), "develop", tmp_path / "clone.git")
    assert caught.value.kind == "misconfigured"


def test_a_push_sends_only_the_ticket_branch_and_may_be_repeated(local, project, tmp_path):
    origin = project / "origin.git"
    main_before = git(origin, "rev-parse", "main")
    local.clone(str(origin), "main", tmp_path / "clone.git")
    commit = commit_on(tmp_path / "clone.git", tmp_path, "ticket/T-001-1")
    local.push(tmp_path / "clone.git", str(origin), "ticket/T-001-1")
    local.push(tmp_path / "clone.git", str(origin), "ticket/T-001-1")
    assert git(origin, "rev-parse", "ticket/T-001-1") == commit and git(origin, "rev-parse", "main") == main_before


def test_a_push_the_forge_refuses_stops_at_once_as_push_refused_with_git_s_words_whole(local, slept, project,
                                                                                          tmp_path):
    origin = project / "origin.git"
    local.clone(str(origin), "main", tmp_path / "clone.git")
    first = commit_on(tmp_path / "clone.git", tmp_path, "ticket/T-001-1", "one")
    local.push(tmp_path / "clone.git", str(origin), "ticket/T-001-1")
    commit_on(tmp_path / "clone.git", tmp_path, "ticket/T-001-1", "two")   # a sibling of the first, not a child
    with pytest.raises(Fault) as caught:
        local.push(tmp_path / "clone.git", str(origin), "ticket/T-001-1")
    # Never rewritten, never retried as a forge that could not be reached, and git's words kept from their start.
    assert git(origin, "rev-parse", "ticket/T-001-1") == first
    assert caught.value.kind == "push_refused" and slept == []
    assert "refs/heads/ticket/T-001-1:refs/heads/ticket/T-001-1 [rejected] (non-fast-forward)" in caught.value.detail
    assert "ticket/T-001-1" in caught.value.detail and f"error: failed to push some refs to '{origin}'" in \
        caught.value.detail and "hint:" not in caught.value.detail


def test_a_push_that_cannot_reach_the_forge_is_still_retried_then_stops_as_forge_unreachable(local, slept, project,
                                                                                               tmp_path):
    local.clone(str(project / "origin.git"), "main", tmp_path / "clone.git")
    commit_on(tmp_path / "clone.git", tmp_path, "ticket/T-001-1")
    with pytest.raises(Fault) as caught:
        local.push(tmp_path / "clone.git", str(tmp_path / "nowhere.git"), "ticket/T-001-1")
    assert caught.value.kind == "forge_unreachable" and slept == [30, 120, 300]


def test_git_s_words_in_an_error_are_whole_lines_from_the_end_with_its_hints_left_out():
    url = "https://github.com/owner/" + "r" * 40 + ".git"
    stderr = (f"To {url}\n ! [rejected]        ticket/T-001-1 -> ticket/T-001-1 (fetch first)\n"
              f"error: failed to push some refs to '{url}'\n" + "hint: Updates were rejected because the remote "
              "contains work that you do not have locally.\n" * 6)
    said = gitio.said(stderr)
    assert said.splitlines() == [f"To {url}", "! [rejected]        ticket/T-001-1 -> ticket/T-001-1 (fetch first)",
                                 f"error: failed to push some refs to '{url}'"]
    assert gitio.said(stderr, most=120) == f"error: failed to push some refs to '{url}'"
    assert gitio.said("x" * 400) == "x" * 297 + "..."


def test_an_unreachable_forge_is_retried_three_times_then_stops(local, slept, tmp_path):
    with pytest.raises(Fault) as caught:
        local.clone(str(tmp_path / "nowhere.git"), "main", tmp_path / "clone.git")
    assert caught.value.kind == "forge_unreachable" and slept == [30, 120, 300]


def test_a_forge_that_comes_back_is_not_a_fault(slept, project, tmp_path, monkeypatch):
    real, failures = gitio.git, [1, 1]

    def flaky(*args, cwd=None):
        if "clone" in args and failures:
            failures.pop()
            raise gitio.GitError("git clone failed: could not resolve host")
        return real(*args, cwd=cwd)

    monkeypatch.setattr(forge.gitio, "git", flaky)
    forge.Local(sleep=slept.append).clone(str(project / "origin.git"), "main", tmp_path / "clone.git")
    assert slept == [30, 120]


def test_a_local_pull_request_is_opened_once_and_then_found(local, project):
    origin = str(project / "origin.git")
    first = local.pull_request(origin, "ticket/T-001-1", "main", "T-001: Write the thing", "body")
    again = local.pull_request(origin, "ticket/T-001-1", "main", "T-001: Write the thing", "body two")
    assert first == {"number": 1, "url": f"{origin}#1", "opened": True}
    assert again == {"number": 1, "url": f"{origin}#1", "opened": False}
    other = local.pull_request(origin, "ticket/T-002-1", "main", "T-002: Other", "body")
    assert other["number"] == 2
    kept = json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())
    assert [(pr["branch"], pr["base"], pr["title"], pr["body"]) for pr in kept] == [
        ("ticket/T-001-1", "main", "T-001: Write the thing", "body two"), ("ticket/T-002-1", "main", "T-002: Other", "body")]


@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    """Puts a shell script named `gh` first on PATH. It appends its arguments to gh.log."""
    def install(script: str) -> Path:
        path = tmp_path / "bin" / "gh"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path / 'gh.log'}\n" + script)
        path.chmod(0o755)
        monkeypatch.setenv("PATH", f"{path.parent}{os.pathsep}{os.environ['PATH']}")
        return tmp_path / "gh.log"
    return install


def test_github_finds_the_open_pull_request_for_a_branch_and_writes_its_title_and_body_anew(fake_gh, slept):
    log = fake_gh("""case "$1 $2" in "pr list") echo '[{"number": 7, "url": "https://github.com/o/r/pull/7", "isDraft": false}]';; esac\n""")
    found = forge.GitHub(sleep=slept.append).pull_request("o/r", "ticket/T-001-1", "main", "T-001: x", "body")
    assert found == {"number": 7, "url": "https://github.com/o/r/pull/7", "opened": False}
    said = log.read_text().splitlines()
    assert said[0] == "pr list --repo o/r --head ticket/T-001-1 --state open --json number,url,isDraft"
    assert said[1].startswith("pr edit 7 --repo o/r --title T-001: x --body-file ") and len(said) == 2


@pytest.mark.parametrize("was, draft, turned", [
    ("true", False, "pr ready 7 --repo o/r"), ("false", True, "pr ready 7 --repo o/r --undo"),
    ("true", True, None), ("false", False, None),
])
def test_github_turns_a_found_pull_request_into_a_draft_or_ready_only_when_it_is_not_already(fake_gh, slept, was,
                                                                                               draft, turned):
    log = fake_gh("""case "$1 $2" in "pr list") echo '[{"number": 7, "url": "https://github.com/o/r/pull/7", "isDraft": """
                  + was + """}]';; esac\n""")
    forge.GitHub(sleep=slept.append).pull_request("o/r", "b", "main", "t", "body", draft=draft)
    said = log.read_text().splitlines()
    assert said[2:] == ([turned] if turned else [])


def test_a_local_pull_request_found_again_takes_the_new_title_body_and_draft_state(local, project):
    origin = str(project / "origin.git")
    local.pull_request(origin, "ticket/T-001-1", "main", "[not passing] T-001: x", "first", draft=True)
    again = local.pull_request(origin, "ticket/T-001-1", "main", "T-001: x", "second", draft=False)
    assert again == {"number": 1, "url": f"{origin}#1", "opened": False}
    (kept,) = json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())
    assert (kept["title"], kept["body"], kept["draft"]) == ("T-001: x", "second", False)


def test_a_branch_s_tip_on_the_forge_is_read_and_a_branch_that_is_not_there_has_none(local, project, tmp_path):
    origin = project / "origin.git"
    assert local.branch_tip(str(origin), "main") == git(origin, "rev-parse", "main")
    assert local.branch_tip(str(origin), "ticket/none") is None


def test_a_branch_tip_that_cannot_be_asked_is_unreachable_at_once(local, slept, tmp_path):
    with pytest.raises(forge.Unreachable):
        local.branch_tip(str(tmp_path / "nowhere.git"), "main")
    assert slept == []


def test_github_opens_a_pull_request_when_there_is_none(fake_gh, slept, tmp_path):
    log = fake_gh("""case "$1 $2" in
  "pr list") echo '[]';;
  "pr create") while [ $# -gt 0 ]; do [ "$1" = --body-file ] && cp "$2" """ + str(tmp_path / "body.txt") + """; shift; done
               echo 'https://github.com/o/r/pull/12';;
esac\n""")
    made = forge.GitHub(sleep=slept.append).pull_request("o/r", "ticket/T-001-1", "main", "T-001: x", "the body\n")
    assert made == {"number": 12, "url": "https://github.com/o/r/pull/12", "opened": True}
    assert (tmp_path / "body.txt").read_text() == "the body\n"
    create = log.read_text().splitlines()[1]
    assert create.startswith("pr create --repo o/r --head ticket/T-001-1 --base main --title T-001: x --body-file ")


def test_github_tells_a_rejected_login_from_an_unreachable_forge_by_asking(fake_gh, slept):
    fake_gh("""case "$1 $2" in "auth status") exit 1;; *) exit 1;; esac\n""")
    with pytest.raises(Fault) as caught:
        forge.GitHub(sleep=slept.append).pull_request("o/r", "b", "main", "t", "body")
    assert caught.value.kind == "login_rejected" and slept == []
    fake_gh("""case "$1 $2" in "auth status") exit 0;; *) exit 1;; esac\n""")
    with pytest.raises(Fault) as caught:
        forge.GitHub(sleep=slept.append).pull_request("o/r", "b", "main", "t", "body")
    assert caught.value.kind == "forge_unreachable" and slept == [30, 120, 300]


def test_github_uses_https_and_the_hosts_gh_login_for_git():
    hub = forge.GitHub()
    assert hub._url("o/r") == "https://github.com/o/r.git"
    assert hub._git_options() == ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]


def test_a_forge_is_built_from_the_repo_and_github_and_local_give_the_classes_they_always_gave(slept):
    hub = forge.for_repo(lanes.Repo(forge="github", name="o/r", base="main"), slept, timeout=7)
    here = forge.for_repo(lanes.Repo(forge="local", name="/x/origin.git", base="main"))
    assert type(hub) is forge.GitHub and type(here) is forge.Local
    assert hub._sleep is slept and hub._timeout == 7 and here._timeout == gitio.LIMIT


def test_a_lost_reply_after_opening_ends_with_the_pull_request_found(slept, project, monkeypatch):
    origin = str(project / "origin.git")
    real, lost = forge.Local._open, [1]

    def open_then_lose_the_reply(self, *args):
        made = real(self, *args)
        if lost:
            lost.pop()
            raise forge.Unreachable("reply lost")
        return made

    monkeypatch.setattr(forge.Local, "_open", open_then_lose_the_reply)
    found = forge.Local(sleep=slept.append).pull_request(origin, "ticket/T-001-1", "main", "T", "body")
    assert found == {"number": 1, "url": f"{origin}#1", "opened": False} and slept == [30]


def test_github_output_that_is_not_a_pull_request_url_is_a_clear_error(fake_gh, slept):
    fake_gh("""case "$1 $2" in "pr list") echo '[]';; "pr create") echo 'something odd';; esac\n""")
    with pytest.raises(forge.ForgeError, match="something odd"):
        forge.GitHub(sleep=slept.append).pull_request("o/r", "b", "main", "t", "body")


def test_a_gh_call_that_runs_past_its_limit_is_an_unreachable_forge(fake_gh, slept):
    fake_gh("""case "$1 $2" in "auth status") exit 0;; *) sleep 5;; esac\n""")
    with pytest.raises(Fault) as caught:
        forge.GitHub(sleep=slept.append, timeout=0.2).pull_request("o/r", "b", "main", "t", "body")
    assert caught.value.kind == "forge_unreachable" and slept == [30, 120, 300]


def test_the_local_forge_reads_a_file_from_the_base_branch(project):
    local = forge.Local(sleep=lambda seconds: None)
    origin = str(project / "origin.git")
    assert local.read_file(origin, "main", "spec/SPEC.md") == "# The thing\n"
    assert local.read_file(origin, "main", "images/dev.Dockerfile") is None


def _gh_answers(monkeypatch, *, out=b"", err=b"", code=0, asked=None):
    def fake(args, **kwargs):
        if asked is not None:
            asked.append((args, kwargs))
        return subprocess.CompletedProcess(args, code, out, err)
    monkeypatch.setattr(forge.subprocess, "run", fake)


def test_github_reads_a_file_raw_and_takes_a_404_for_absent(monkeypatch):
    hub = forge.GitHub(sleep=lambda seconds: None)
    asked: list = []
    _gh_answers(monkeypatch, out=b"ARG AIRLOCK_BASE\n", asked=asked)
    assert hub.read_file("o/r", "main", "there") == "ARG AIRLOCK_BASE\n"
    assert asked[0][0] == ["gh", "api", "-H", "Accept: application/vnd.github.raw", "repos/o/r/contents/there?ref=main"]
    _gh_answers(monkeypatch, err=b"gh: Not Found (HTTP 404)", code=1)
    assert hub.read_file("o/r", "main", "absent") is None


def test_github_gives_a_file_s_text_exactly_with_its_line_endings(monkeypatch):
    hub = forge.GitHub(sleep=lambda seconds: None)
    _gh_answers(monkeypatch, out=b"ARG AIRLOCK_BASE\r\nFROM ${AIRLOCK_BASE}\r\n")
    assert hub.read_file("o/r", "main", "there") == "ARG AIRLOCK_BASE\r\nFROM ${AIRLOCK_BASE}\r\n"


def test_github_encodes_the_path_and_the_branch_in_the_request(monkeypatch):
    hub = forge.GitHub(sleep=lambda seconds: None)
    asked: list = []
    _gh_answers(monkeypatch, out=b"x", asked=asked)
    hub.read_file("o/r", "release/1.0", "images/dev file.Dockerfile")
    assert asked[0][0][-1] == "repos/o/r/contents/images/dev%20file.Dockerfile?ref=release%2F1.0"


def test_github_says_a_file_that_is_not_text_cannot_be_read_and_is_not_absent(monkeypatch):
    hub = forge.GitHub(sleep=lambda seconds: None)
    _gh_answers(monkeypatch, out=b"\xff\xfe")
    with pytest.raises(forge.Unreachable, match="not UTF-8 text"):
        hub.read_file("o/r", "main", "there")


def test_github_says_so_when_it_cannot_be_asked_about_a_file(monkeypatch):
    hub = forge.GitHub(sleep=lambda seconds: None)
    _gh_answers(monkeypatch, err=b"no network", code=1)
    with pytest.raises(forge.Unreachable):
        hub.read_file("o/r", "main", "there")


def test_the_local_forge_and_git_keep_a_file_s_line_endings_exactly(project):
    seed = project.parent / "seed"
    (seed / "crlf.txt").write_bytes(b"a\r\nb\r\n")
    git(seed, "config", "core.autocrlf", "false")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "crlf")
    git(seed, "push", "-q", str(project / "origin.git"), "main")
    origin = project / "origin.git"
    assert forge.Local(sleep=lambda seconds: None).read_file(str(origin), "main", "crlf.txt") == "a\r\nb\r\n"
    assert gitio.show(origin, gitio.rev(origin, "main"), "crlf.txt") == "a\r\nb\r\n"


def test_a_local_pull_request_is_open_until_a_person_merges_or_closes_it(local, project):
    from engine_helpers import reviewed
    origin = project / "origin.git"
    assert local.pr_state(str(origin), "ticket/T-001-1") is None
    local.pull_request(str(origin), "ticket/T-001-1", "main", "T-001: Write the thing", "body")
    assert local.pr_state(str(origin), "ticket/T-001-1") == "open"
    reviewed(origin, "ticket/T-001-1", "merged")
    assert local.pr_state(str(origin), "ticket/T-001-1") == "merged"
    assert local.pull_request(str(origin), "ticket/T-001-1", "main", "t", "b")["opened"] is True   # a new one


@pytest.mark.parametrize("listed, state", [
    ([], None), ([{"state": "OPEN"}], "open"), ([{"state": "MERGED"}], "merged"), ([{"state": "CLOSED"}], "closed"),
    ([{"state": "CLOSED"}, {"state": "OPEN"}], "open"), ([{"state": "CLOSED"}, {"state": "MERGED"}], "merged"),
])
def test_github_s_answer_is_read_as_open_before_merged_before_closed(monkeypatch, listed, state):
    hub = forge.GitHub(sleep=lambda seconds: None)
    asked: list[tuple] = []
    monkeypatch.setattr(hub, "_gh", lambda *args: asked.append(args) or json.dumps(listed))
    assert hub.pr_state("o/r", "ticket/T-001-1") == state
    assert asked == [("pr", "list", "--repo", "o/r", "--head", "ticket/T-001-1", "--state", "all", "--json", "state")]


@pytest.mark.parametrize("answer", ["not json", "{}", "[1]", '[{"state": 5}]'])
def test_an_answer_about_a_pull_request_that_cannot_be_read_is_not_taken_for_none(monkeypatch, answer):
    hub = forge.GitHub(sleep=lambda seconds: None)
    monkeypatch.setattr(hub, "_gh", lambda *args: answer)
    with pytest.raises(forge.Unreachable, match="cannot be read"):
        hub.pr_state("o/r", "ticket/T-001-1")


def test_a_local_pull_request_counts_as_merged_once_its_branch_is_in_the_base_branch(local, project, tmp_path):
    origin = project / "origin.git"
    tip = commit_on(origin, tmp_path, "ticket/T-001-1")
    local.pull_request(str(origin), "ticket/T-001-1", "main", "T-001: Write the thing", "body")
    assert local.pr_state(str(origin), "ticket/T-001-1") == "open"
    git(origin, "update-ref", "refs/heads/main", tip)          # what a person's merge leaves in the bare repository
    assert local.pr_state(str(origin), "ticket/T-001-1") == "merged"


def test_a_local_pull_request_is_closed_by_its_entry_and_counts_by_it_once_its_branch_is_gone(local, project, tmp_path):
    from engine_helpers import reviewed
    origin = project / "origin.git"
    commit_on(origin, tmp_path, "ticket/T-001-1")
    local.pull_request(str(origin), "ticket/T-001-1", "main", "T-001: Write the thing", "body")
    reviewed(origin, "ticket/T-001-1", "closed")
    assert local.pr_state(str(origin), "ticket/T-001-1") == "closed"
    git(origin, "update-ref", "-d", "refs/heads/ticket/T-001-1")
    assert local.pr_state(str(origin), "ticket/T-001-1") == "closed"


def test_a_branch_in_the_base_branch_with_no_local_pull_request_has_none(local, project):
    origin = project / "origin.git"
    git(origin, "update-ref", "refs/heads/ticket/T-001-1", git(origin, "rev-parse", "main"))
    assert local.pr_state(str(origin), "ticket/T-001-1") is None


@pytest.mark.parametrize("text", ["not json", "{}", "[1]", '[{"number": 1}]'])
def test_a_damaged_local_pull_request_file_cannot_be_read_and_is_not_a_traceback(local, project, text):
    origin = project / "origin.git"
    (origin / "airlock-pull-requests.json").write_text(text)
    with pytest.raises(forge.Unreachable, match="the local pull request file cannot be read"):
        local.pr_state(str(origin), "ticket/T-001-1")


@pytest.mark.parametrize("text", ["not json", "{}", "[1]", '[{"number": 1}]'])
def test_opening_a_local_pull_request_over_a_damaged_file_is_an_unreachable_forge_not_a_traceback(local, project, slept,
                                                                                                 text):
    origin = project / "origin.git"
    (origin / "airlock-pull-requests.json").write_text(text)
    with pytest.raises(Fault) as caught:
        local.pull_request(str(origin), "ticket/T-001-1", "main", "T-001: Write the thing", "body")
    assert caught.value.kind == "forge_unreachable" and "the local pull request file cannot be read" in caught.value.detail
    assert (origin / "airlock-pull-requests.json").read_text() == text and slept == [30, 120, 300]


def test_a_local_draft_pull_request_is_recorded_as_a_draft_and_an_open_one_is_reused(local, project):
    origin = str(project / "origin.git")
    made = local.pull_request(origin, "ticket/T-001-1", "main", "[not passing] T-001: x", "body", draft=True)
    assert made == {"number": 1, "url": f"{origin}#1", "opened": True}
    assert local.pull_request(origin, "ticket/T-001-1", "main", "t", "b", draft=True)["opened"] is False
    local.pull_request(origin, "ticket/T-002-1", "main", "T-002: y", "body")
    kept = json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())
    assert [pr["draft"] for pr in kept] == [True, False]


def test_github_opens_a_draft_with_the_draft_flag(fake_gh, slept):
    log = fake_gh("""case "$1 $2" in
  "pr list") echo '[]';;
  "pr create") echo 'https://github.com/o/r/pull/12';;
esac\n""")
    forge.GitHub(sleep=slept.append).pull_request("o/r", "ticket/T-001-1", "main", "t", "body", draft=True)
    create = log.read_text().splitlines()[1]
    assert create.startswith("pr create --repo o/r --head ticket/T-001-1 --base main --title t --draft --body-file ")


@pytest.mark.parametrize("made, url, ok", [
    (forge.GitHub(), "https://github.com/owner/repo/pull/12", True),
    (forge.GitHub(), "https://github.com/Owner/Repo/pull/12", True),
    (forge.GitHub(), "https://github.com/owner/repo/pull/012", False),
    (forge.GitHub(), "https://github.com/owner/other/pull/12", False),
    (forge.GitHub(), "https://github.com/owner/repo/pull/12/files", False),
    (forge.GitHub(), "https://github.com.evil.example/owner/repo/pull/12", False),
    (forge.GitHub(), "http://github.com/owner/repo/pull/12", False),
    (forge.GitLab(host="gitlab.example.com"), "https://gitlab.example.com/owner/repo/-/merge_requests/4", True),
    (forge.GitLab(host="gitlab.example.com"), "https://gitlab.example.com/owner/repo/-/merge_requests/4x", False),
    (forge.GitLab(host="gitlab.example.com"), "https://evil.example/owner/repo/-/merge_requests/4", False),
    (forge.Local(), "https://github.com/owner/repo/pull/12", False),
    (forge.GitHub(), None, False),
])
def test_only_the_forge_s_own_address_for_a_pull_request_of_the_project_is_taken_for_one(made, url, ok):
    assert made.pull_address("owner/repo", url) is ok
