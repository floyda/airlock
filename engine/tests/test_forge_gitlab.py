import json
import os
from pathlib import Path

import pytest

from airlock_engine import forge, gitio, lanes
from airlock_engine.faults import Fault

MR = '{"iid": 7, "web_url": "https://gitlab.com/g/p/-/merge_requests/7", "draft": false}'


@pytest.fixture
def slept():
    return []


@pytest.fixture
def fake_glab(tmp_path, monkeypatch):
    """Puts a shell script named `glab` first on PATH. It appends its arguments to glab.log, one call a line, and the
    JSON body it is given with --input to bodies.log. The script answers by a case on "$5 $6": the method and the
    path of `glab api --hostname HOST -X METHOD PATH`."""
    def install(script: str) -> Path:
        path = tmp_path / "bin" / "glab"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path / 'glab.log'}\n"
                        f"for each in \"$@\"; do [ \"$was\" = --input ] && {{ cat \"$each\"; echo; }} >> "
                        f"{tmp_path / 'bodies.log'}; was=$each; done\n" + script)
        path.chmod(0o755)
        monkeypatch.setenv("PATH", f"{path.parent}{os.pathsep}{os.environ['PATH']}")
        return tmp_path / "glab.log"
    return install


def bodies(log: Path) -> list[dict]:
    return [json.loads(line) for line in (log.parent / "bodies.log").read_text().splitlines()]


def test_gitlab_finds_the_open_merge_request_for_a_branch_and_writes_its_title_and_body_anew(fake_glab, slept):
    log = fake_glab(f"""case "$5 $6" in "GET projects/g%2Fp/merge_requests?"*) echo '[{MR}]';; *) echo '{{}}';; esac\n""")
    found = forge.GitLab(sleep=slept.append).pull_request("g/p", "ticket/T-001-1", "main", "T-001: x", "body\n")
    assert found == {"number": 7, "url": "https://gitlab.com/g/p/-/merge_requests/7", "opened": False}
    said = log.read_text().splitlines()
    assert said[0] == ("api --hostname gitlab.com -X GET projects/g%2Fp/merge_requests"
                       "?source_branch=ticket%2FT-001-1&state=opened&per_page=100")
    assert said[1].startswith("api --hostname gitlab.com -X PUT projects/g%2Fp/merge_requests/7 --input ")
    assert len(said) == 2 and bodies(log) == [{"title": "T-001: x", "description": "body\n"}]


@pytest.mark.parametrize("draft, title", [(False, "T-001: x"), (True, "Draft: [not passing] T-001: x")])
def test_gitlab_opens_a_merge_request_when_there_is_none_as_a_draft_or_not(fake_glab, slept, draft, title):
    log = fake_glab(f"""case "$5 $6" in
  "GET projects/g%2Fp/merge_requests?"*) echo '[]';;
  "POST projects/g%2Fp/merge_requests") echo '{MR}';;
esac\n""")
    given = "[not passing] T-001: x" if draft else "T-001: x"
    made = forge.GitLab(sleep=slept.append).pull_request("g/p", "ticket/T-001-1", "main", given, "the body\n",
                                                         draft=draft)
    assert made == {"number": 7, "url": "https://gitlab.com/g/p/-/merge_requests/7", "opened": True}
    assert log.read_text().splitlines()[1].startswith("api --hostname gitlab.com -X POST projects/g%2Fp/merge_requests "
                                                      "--input ")
    assert bodies(log) == [{"source_branch": "ticket/T-001-1", "target_branch": "main", "title": title,
                            "description": "the body\n"}]


@pytest.mark.parametrize("was, draft, given, title", [
    ("true", False, "T-001: x", "T-001: x"),                                   # comes off
    ("false", True, "[not passing] T-001: x", "Draft: [not passing] T-001: x"),  # goes on
    ("true", True, "[not passing] T-001: x", "Draft: [not passing] T-001: x"),
    ("true", True, "Draft: [not passing] T-001: x", "Draft: [not passing] T-001: x"),  # never doubled
])
def test_gitlab_puts_the_draft_prefix_on_and_takes_it_off_in_a_rewrite_and_never_doubles_it(fake_glab, slept, was,
                                                                                            draft, given, title):
    found = MR.replace('"draft": false', f'"draft": {was}')
    log = fake_glab(f"""case "$5 $6" in "GET "*) echo '[{found}]';; *) echo '{{}}';; esac\n""")
    forge.GitLab(sleep=slept.append).pull_request("g/p", "b", "main", given, "body", draft=draft)
    assert len(log.read_text().splitlines()) == 2   # one call sets both the words and the draft state
    assert bodies(log) == [{"title": title, "description": "body"}]


def test_gitlab_reaches_a_nested_project_on_another_host_encoded_and_with_the_host_as_its_own_argument(fake_glab,
                                                                                                    slept):
    reply = '{"iid": 3, "web_url": "https://gitlab.example.com/g/sub/p/-/merge_requests/3"}'
    log = fake_glab(f"""case "$3 $5 $6" in
  "gitlab.example.com GET projects/g%2Fsub%2Fp/merge_requests?"*) echo '[]';;
  "gitlab.example.com POST projects/g%2Fsub%2Fp/merge_requests") echo '{reply}';;
  *) exit 1;;
esac\n""")
    lab = forge.GitLab(sleep=slept.append, host="gitlab.example.com")
    made = lab.pull_request("g/sub/p", "ticket/a&b=c?d#e", "main", "t", "body")
    assert made["url"] == "https://gitlab.example.com/g/sub/p/-/merge_requests/3"
    assert log.read_text().splitlines()[0].endswith("?source_branch=ticket%2Fa%26b%3Dc%3Fd%23e&state=opened&per_page=100")
    assert lab._url("g/sub/p") == "https://gitlab.example.com/g/sub/p.git"
    assert lab._git_options() == ["-c", "credential.helper=", "-c", "credential.helper=!glab auth git-credential"]


def test_gitlab_api_is_called_with_each_part_as_its_own_argument(monkeypatch):
    asked: list = []

    def fake(args, **kwargs):
        asked.append(args)
        return forge.subprocess.CompletedProcess(args, 0, b"[]", b"")

    monkeypatch.setattr(forge.subprocess, "run", fake)
    forge.GitLab(host="gitlab.example.com").pr_state("g/-p", "-b")
    assert asked == [["glab", "api", "--hostname", "gitlab.example.com", "-X", "GET",
                      "projects/g%2F-p/merge_requests?source_branch=-b&state=all&per_page=100"]]


def test_a_gitlab_forge_will_not_be_built_for_a_host_that_is_not_a_bare_name():
    for host in ("--help", "https://gitlab.com", "gitlab.com/x", "GITLAB.COM"):
        with pytest.raises(Fault) as caught:
            forge.GitLab(host=host)
        assert caught.value.kind == "misconfigured"


@pytest.mark.parametrize("listed, state", [
    ([], None), ([{"state": "opened"}], "open"), ([{"state": "locked"}], "open"), ([{"state": "merged"}], "merged"),
    ([{"state": "closed"}], "closed"), ([{"state": "closed"}, {"state": "opened"}], "open"),
    ([{"state": "closed"}, {"state": "merged"}], "merged"),
])
def test_gitlab_s_answer_is_read_as_open_before_merged_before_closed_and_locked_is_open(monkeypatch, listed, state):
    lab = forge.GitLab(sleep=lambda seconds: None)
    asked: list[tuple] = []
    monkeypatch.setattr(lab, "_api", lambda *args, **kwargs: asked.append(args) or json.dumps(listed).encode())
    assert lab.pr_state("g/p", "ticket/T-001-1") == state
    assert asked == [("GET", "projects/g%2Fp/merge_requests?source_branch=ticket%2FT-001-1&state=all&per_page=100")]


def test_gitlab_counts_only_merge_requests_from_the_project_itself_not_from_a_fork(monkeypatch):
    lab = forge.GitLab(sleep=lambda seconds: None)
    listed = [{"state": "opened", "source_project_id": 9, "target_project_id": 1},
              {"state": "merged", "source_project_id": 1, "target_project_id": 1}]
    monkeypatch.setattr(lab, "_api", lambda *args, **kwargs: json.dumps(listed).encode())
    assert lab.pr_state("g/p", "b") == "merged"
    monkeypatch.setattr(lab, "_api", lambda *args, **kwargs: json.dumps(listed[:1]).encode())
    assert lab._find("g/p", "b") is None   # the fork's open one is not ours to rewrite


@pytest.mark.parametrize("answer", [b"not json", b'{"state": "opened"}', b'[{"state": 1}]', b'["opened"]',
                                    b'[{"state": "pending"}]', b"[{}]", b"null"])
def test_an_answer_about_a_merge_request_that_cannot_be_read_is_not_taken_for_none(monkeypatch, answer):
    lab = forge.GitLab(sleep=lambda seconds: None)
    monkeypatch.setattr(lab, "_api", lambda *args, **kwargs: answer)
    with pytest.raises(forge.Unreachable, match="cannot be read"):
        lab.pr_state("g/p", "b")


@pytest.mark.parametrize("answer", [b"not json", b"{}", b'[{"iid": "7", "web_url": "https://gitlab.com/x"}]',
                                    b'[{"iid": true, "web_url": "https://gitlab.com/x"}]', b'[{"iid": 7}]',
                                    b'[{"iid": 7, "web_url": "https://elsewhere.example/x"}]', b"[1]"])
def test_a_found_merge_request_that_cannot_be_read_is_an_unreachable_forge_and_is_retried(monkeypatch, slept, answer):
    lab = forge.GitLab(sleep=slept.append)
    monkeypatch.setattr(lab, "_api", lambda *args, **kwargs: answer)
    monkeypatch.setattr(lab, "_login_ok", lambda: True)
    with pytest.raises(Fault) as caught:
        lab.pull_request("g/p", "b", "main", "t", "body")
    assert caught.value.kind == "forge_unreachable" and "cannot be read" in caught.value.detail
    assert slept == [30, 120, 300]


@pytest.mark.parametrize("reply", ["something odd", "[]",
                                   '{"iid": "7", "web_url": "https://gitlab.com/g/p/-/merge_requests/7"}',
                                   '{"iid": 7, "web_url": "https://elsewhere.example/g/p/-/merge_requests/7"}',
                                   '{"iid": 7, "web_url": "https://gitlab.com.elsewhere.example/x"}', '{"iid": 7}'])
def test_gitlab_s_reply_that_is_not_a_merge_request_is_a_clear_error(fake_glab, slept, reply):
    fake_glab(f"""case "$5 $6" in "GET "*) echo '[]';; "POST "*) echo '{reply}';; esac\n""")
    with pytest.raises(forge.ForgeError, match="did not answer with a merge request"):
        forge.GitLab(sleep=slept.append).pull_request("g/p", "b", "main", "t", "body")
    assert slept == []


def test_gitlab_tells_a_rejected_login_from_an_unreachable_forge_by_asking(fake_glab, slept):
    log = fake_glab("""case "$1 $2" in "auth status") exit 1;; *) exit 1;; esac\n""")
    with pytest.raises(Fault) as caught:
        forge.GitLab(sleep=slept.append, host="gitlab.example.com").pull_request("g/p", "b", "main", "t", "body")
    assert caught.value.kind == "login_rejected" and slept == []
    assert "auth status --hostname gitlab.example.com" in log.read_text().splitlines()
    fake_glab("""case "$1 $2" in "auth status") exit 0;; *) exit 1;; esac\n""")
    with pytest.raises(Fault) as caught:
        forge.GitLab(sleep=slept.append).pull_request("g/p", "b", "main", "t", "body")
    assert caught.value.kind == "forge_unreachable" and slept == [30, 120, 300]


def test_a_glab_call_that_runs_past_its_limit_is_an_unreachable_forge(fake_glab, slept):
    fake_glab("""case "$1 $2" in "auth status") exit 0;; *) sleep 5;; esac\n""")
    with pytest.raises(Fault) as caught:
        forge.GitLab(sleep=slept.append, timeout=0.2).pull_request("g/p", "b", "main", "t", "body")
    assert caught.value.kind == "forge_unreachable" and "timed out" in caught.value.detail


def test_gitlab_without_glab_installed_is_a_misconfiguration(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(Fault) as caught:
        forge.GitLab().pr_state("g/p", "b")
    assert caught.value.kind == "misconfigured" and caught.value.detail == "glab is not installed"


def test_gitlab_reads_a_file_byte_for_byte_with_its_path_and_branch_encoded(fake_glab):
    log = fake_glab("""printf 'ARG AIRLOCK_BASE\\r\\nFROM ${AIRLOCK_BASE}\\r\\n'\n""")
    text = forge.GitLab().read_file("g/sub/p", "release/1.0", "images/dev file.Dockerfile")
    assert text == "ARG AIRLOCK_BASE\r\nFROM ${AIRLOCK_BASE}\r\n"
    assert log.read_text().splitlines() == [
        "api --hostname gitlab.com -X GET projects/g%2Fsub%2Fp/repository/files/images%2Fdev%20file.Dockerfile/raw"
        "?ref=release%2F1.0"]


def test_gitlab_takes_a_404_for_a_file_that_is_not_there(fake_glab):
    # What `glab api` prints for a missing file is to be confirmed against the real one; it names the status.
    fake_glab("""echo 'glab: 404 Not Found (HTTP 404)' >&2; exit 1\n""")
    assert forge.GitLab().read_file("g/p", "main", "absent") is None


def test_gitlab_says_a_file_that_is_not_text_cannot_be_read_and_is_not_absent(fake_glab):
    fake_glab("""printf '\\377\\376'\n""")
    with pytest.raises(forge.Unreachable, match="not UTF-8 text"):
        forge.GitLab().read_file("g/p", "main", "there")


def test_gitlab_says_so_when_it_cannot_be_asked_about_a_file(fake_glab):
    fake_glab("""echo 'dial tcp: lookup gitlab.com: no such host' >&2; exit 1\n""")
    with pytest.raises(forge.Unreachable, match="no such host"):
        forge.GitLab().read_file("g/p", "main", "there")


@pytest.mark.parametrize("project, settings", [
    ({"builds_access_level": "enabled", "ci_config_path": ""}, {"enabled": True, "config_path": ".gitlab-ci.yml"}),
    ({"builds_access_level": "private", "ci_config_path": None}, {"enabled": True, "config_path": ".gitlab-ci.yml"}),
    ({"builds_access_level": "disabled", "jobs_enabled": True}, {"enabled": False, "config_path": ".gitlab-ci.yml"}),
    ({"jobs_enabled": False, "ci_config_path": "ci/pipeline.yml"}, {"enabled": False, "config_path": "ci/pipeline.yml"}),
    ({"builds_access_level": "enabled", "ci_config_path": "ci/pipeline.yml"},
     {"enabled": True, "config_path": "ci/pipeline.yml"}),
    ({}, {"enabled": None, "config_path": ".gitlab-ci.yml"}),
])
def test_gitlab_says_whether_pipelines_are_on_and_where_their_configuration_lives(monkeypatch, project, settings):
    lab = forge.GitLab()
    asked: list[tuple] = []
    monkeypatch.setattr(lab, "_api", lambda *args, **kwargs: asked.append(args) or json.dumps(project).encode())
    assert lab.ci_settings("g/sub/p") == settings
    assert asked == [("GET", "projects/g%2Fsub%2Fp")]


@pytest.mark.parametrize("answer", [b"not json", b"[]", b"null"])
def test_gitlab_s_pipeline_settings_that_cannot_be_read_are_unknown(monkeypatch, answer):
    lab = forge.GitLab()
    monkeypatch.setattr(lab, "_api", lambda *args, **kwargs: answer)
    assert lab.ci_settings("g/p") == {"enabled": None, "config_path": ".gitlab-ci.yml"}


def test_gitlab_s_pipeline_settings_that_cannot_be_asked_are_unknown(fake_glab):
    fake_glab("""exit 1\n""")
    assert forge.GitLab().ci_settings("g/p") == {"enabled": None, "config_path": ".gitlab-ci.yml"}


@pytest.mark.parametrize("rule, options", [("on_pass", ["-o", "ci.skip"]), ("skip", ["-o", "ci.skip"]), ("run", [])])
def test_a_push_to_gitlab_skips_its_pipeline_unless_the_rule_is_run(monkeypatch, tmp_path, rule, options):
    asked: list = []
    monkeypatch.setattr(forge.gitio, "git", lambda *args, cwd=None, **kwargs: asked.append(args) or "")
    lab = forge.GitLab(pipelines=rule)
    assert lab.push_options() == options
    lab.push(tmp_path, "g/p", "ticket/T-001-1")
    assert asked == [("-c", "credential.helper=", "-c", "credential.helper=!glab auth git-credential", "push", "--quiet",
                      *options, "https://gitlab.com/g/p.git", "refs/heads/ticket/T-001-1:refs/heads/ticket/T-001-1")]


def test_github_and_local_push_with_no_options_and_the_command_line_they_always_had(monkeypatch, tmp_path):
    asked: list = []
    monkeypatch.setattr(forge.gitio, "git", lambda *args, cwd=None, **kwargs: asked.append(args) or "")
    assert forge.GitHub().push_options() == [] and forge.Local().push_options() == []
    forge.GitHub().push(tmp_path, "o/r", "b")
    forge.Local().push(tmp_path, "/x/origin.git", "b")
    assert asked == [("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential", "push", "--quiet",
                      "https://github.com/o/r.git", "refs/heads/b:refs/heads/b"),
                     ("push", "--quiet", "/x/origin.git", "refs/heads/b:refs/heads/b")]


def test_a_gitlab_repo_is_built_into_a_gitlab_forge_with_its_host_and_pipeline_rule(slept):
    repo = lanes.Repo(forge="gitlab", host="gitlab.example.com", name="g/p", base="main", pipelines="run")
    lab = forge.for_repo(repo, slept, timeout=7)
    assert type(lab) is forge.GitLab and lab.host == "gitlab.example.com" and lab.pipelines == "run"
    assert lab._sleep is slept and lab._timeout == 7
    lab = forge.for_repo(lanes.Repo(forge="gitlab", name="g/p", base="main"))
    assert lab.host == "gitlab.com" and lab.pipelines == "on_pass" and lab._timeout == gitio.LIMIT
