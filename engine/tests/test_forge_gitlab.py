import json
import os
from pathlib import Path

import pytest
import yaml

from airlock_engine import forge, gitio, lanes
from airlock_engine.faults import Fault
from engine_helpers import git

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
    log = fake_glab(f"""case "$5 $6" in "GET projects/g%2Fp/merge_requests?"*) echo '[{MR}]';; *) echo '{MR}';; esac\n""")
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
    log = fake_glab(f"""case "$5 $6" in "GET "*) echo '[{found}]';; *) echo '{found}';; esac\n""")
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
                                    b'[{"state": "pending"}]', b"[{}]", b"null", b'[{"state": ["opened"]}]',
                                    b'[{"state": {"a": 1}}]', pytest.param(b"[" * 200000, id="nested too deep")])
def test_an_answer_about_a_merge_request_that_cannot_be_read_is_not_taken_for_none(monkeypatch, answer):
    lab = forge.GitLab(sleep=lambda seconds: None)
    monkeypatch.setattr(lab, "_api", lambda *args, **kwargs: answer)
    with pytest.raises(forge.Unreachable, match="cannot be read"):
        lab.pr_state("g/p", "b")


@pytest.mark.parametrize("answer", [b"not json", b"{}", b'[{"iid": "7", "web_url": "https://gitlab.com/x"}]',
                                    b'[{"iid": true, "web_url": "https://gitlab.com/x"}]', b'[{"iid": 7}]',
                                    b'[{"iid": 7, "web_url": "https://elsewhere.example/x"}]', b"[1]",
                                    b'[{"iid": 7, "web_url": "http://gitlab.com/g/p/-/merge_requests/7"}]',
                                    b'[{"iid": 0, "web_url": "https://gitlab.com/x"}]', pytest.param(b"[" * 200000, id="nested too deep")])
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
                                   '{"iid": 7, "web_url": "https://gitlab.com.elsewhere.example/x"}', '{"iid": 7}',
                                   '{"iid": 7, "web_url": "http://gitlab.com/g/p/-/merge_requests/7"}',
                                   '{"iid": -7, "web_url": "https://gitlab.com/g/p/-/merge_requests/7"}',
                                   '{"iid": 0, "web_url": "https://gitlab.com/g/p/-/merge_requests/7"}',
                                   '{"iid": 7, "web_url": "https://gitlab.com/x\\u001b[31m\\nnext line"}',
                                   '{"iid": 7, "web_url": "https://gitlab.com/x y"}', pytest.param("[" * 5000, id="nested too deep")])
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
    # As the real `glab api` was measured to answer on gitlab.com.
    fake_glab("""echo '{"message":"404 File Not Found"}'; echo 'glab: 404 File Not Found (HTTP 404)' >&2; exit 1\n""")
    assert forge.GitLab().read_file("g/p", "main", "absent") is None


@pytest.mark.parametrize("missing", ["404 Commit Not Found", "404 Project Not Found", "404 Not Found"])
def test_gitlab_says_a_missing_branch_or_project_is_an_error_not_a_missing_file(fake_glab, missing):
    fake_glab(f"""echo '{{"message":"{missing}"}}'; echo 'glab: {missing} (HTTP 404)' >&2; exit 1\n""")
    with pytest.raises(forge.Unreachable, match=missing):
        forge.GitLab().read_file("g/p", "gone", "there")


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
    ({"builds_access_level": "disabled", "jobs_enabled": True}, {"enabled": False, "config_path": None}),
    ({"jobs_enabled": False, "ci_config_path": "ci/pipeline.yml"}, {"enabled": False, "config_path": "ci/pipeline.yml"}),
    ({"builds_access_level": "enabled", "ci_config_path": "ci/pipeline.yml"},
     {"enabled": True, "config_path": "ci/pipeline.yml"}),
    ({}, {"enabled": None, "config_path": None}),   # a key that is not there is not the default
    ({"builds_access_level": "enabled", "ci_config_path": 7}, {"enabled": True, "config_path": None}),
])
def test_gitlab_says_whether_pipelines_are_on_and_where_their_configuration_lives(monkeypatch, project, settings):
    lab = forge.GitLab()
    asked: list[tuple] = []
    monkeypatch.setattr(lab, "_api", lambda *args, **kwargs: asked.append(args) or json.dumps(project).encode())
    assert lab.ci_settings("g/sub/p") == settings
    assert asked == [("GET", "projects/g%2Fsub%2Fp")]


@pytest.mark.parametrize("answer", [b"not json", b"[]", b"null", pytest.param(b"[" * 200000, id="nested too deep")])
def test_gitlab_s_pipeline_settings_that_cannot_be_read_are_unknown_and_not_the_default(monkeypatch, answer):
    lab = forge.GitLab()
    monkeypatch.setattr(lab, "_api", lambda *args, **kwargs: answer)
    assert lab.ci_settings("g/p") == {"enabled": None, "config_path": None}


def test_gitlab_s_pipeline_settings_that_cannot_be_asked_are_unknown_and_not_the_default(fake_glab, tmp_path,
                                                                                          monkeypatch):
    fake_glab("""exit 1\n""")
    assert forge.GitLab().ci_settings("g/p") == {"enabled": None, "config_path": None}
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))   # no glab at all
    assert forge.GitLab().ci_settings("g/p") == {"enabled": None, "config_path": None}


@pytest.mark.parametrize("project", ['{"builds_access_level": "enabled"}', '{"ci_config_path": 7}', '{}',
                                     '{"id": 1, "builds_access_level": "enabled"}', '{"message": "401 Unauthorized"}',
                                     '{"ci_config_path": ["ci/pipeline.yml"]}', '{"ci_config_path": 5}'])
def test_gitlab_s_ci_rule_is_not_guessed_when_the_project_does_not_say_where_its_configuration_is(fake_glab, tmp_path,
                                                                                                project):
    fake_glab(f"""case "$1 $2" in "auth status") exit 0;; *) echo '{project}';; esac\n""")
    clone, base = based(tmp_path, {".gitlab-ci.yml": "a: 1\n"})
    slept: list = []
    with pytest.raises(Fault) as caught:
        forge.GitLab(sleep=slept.append).ci_rule("g/p", clone, base)
    assert caught.value.kind == "forge_unreachable" and slept == [30, 120, 300]


@pytest.mark.parametrize("rule, options", [("on_pass", ["-o", "ci.skip"]), ("skip", ["-o", "ci.skip"]), ("gate", ["-o", "ci.skip"]),
                                           ("run", [])])
def test_a_push_to_gitlab_skips_its_pipeline_unless_the_rule_is_run(monkeypatch, tmp_path, rule, options):
    asked: list = []
    monkeypatch.setattr(forge.gitio, "git", lambda *args, cwd=None, **kwargs: asked.append(args) or "")
    lab = forge.GitLab(pipelines=rule)
    assert lab.push_options() == options
    lab.push(tmp_path, "g/p", "ticket/T-001-1")
    assert asked == [("-c", "credential.helper=", "-c", "credential.helper=!glab auth git-credential", "push", "--quiet",
                      "--porcelain", *options, "https://gitlab.com/g/p.git", "refs/heads/ticket/T-001-1:refs/heads/ticket/T-001-1")]


def test_github_and_local_push_with_no_options_and_the_command_line_they_always_had(monkeypatch, tmp_path):
    asked: list = []
    monkeypatch.setattr(forge.gitio, "git", lambda *args, cwd=None, **kwargs: asked.append(args) or "")
    assert forge.GitHub().push_options() == [] and forge.Local().push_options() == []
    forge.GitHub().push(tmp_path, "o/r", "b")
    forge.Local().push(tmp_path, "/x/origin.git", "b")
    assert asked == [("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential", "push", "--quiet",
                      "--porcelain", "https://github.com/o/r.git", "refs/heads/b:refs/heads/b"),
                     ("push", "--quiet", "--porcelain", "/x/origin.git", "refs/heads/b:refs/heads/b")]


def test_a_gitlab_repo_is_built_into_a_gitlab_forge_with_its_host_and_pipeline_rule(slept):
    repo = lanes.Repo(forge="gitlab", host="gitlab.example.com", name="g/p", base="main", pipelines="run")
    lab = forge.for_repo(repo, slept, timeout=7)
    assert type(lab) is forge.GitLab and lab.host == "gitlab.example.com" and lab.pipelines == "run"
    assert lab._sleep is slept and lab._timeout == 7
    lab = forge.for_repo(lanes.Repo(forge="gitlab", name="g/p", base="main"))
    assert lab.host == "gitlab.com" and lab.pipelines == "gate" and lab._timeout == gitio.LIMIT


def based(tmp_path: Path, files: dict[str, str]) -> tuple[Path, str]:
    """A bare clone whose one commit holds these files, as prepare's clone holds the base branch. Returns it and
    the commit."""
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    for path, text in {"README.md": "x\n", **files}.items():
        (seed / path).parent.mkdir(parents=True, exist_ok=True)
        (seed / path).write_text(text)
    git(seed, "add", ".")
    git(seed, "-c", "user.name=o", "-c", "user.email=o@example.invalid", "commit", "-q", "-m", "base")
    clone = tmp_path / "clone.git"
    gitio.git("clone", "--quiet", "--bare", str(seed), str(clone))
    return clone, gitio.rev(clone, "main")


def ruled(fake_glab, tmp_path, files: dict[str, str], settings: dict | None = None) -> dict:
    project = json.dumps({"builds_access_level": "enabled", "ci_config_path": "", **(settings or {})})
    fake_glab(f"""case "$5 $6" in "GET projects/g%2Fp") echo '{project}';; *) exit 1;; esac\n""")
    clone, base = based(tmp_path, files)
    return forge.GitLab(sleep=lambda seconds: None).ci_rule("g/p", clone, base)


def test_gitlab_guards_the_default_configuration_file(fake_glab, tmp_path):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": "test: {script: [x]}\n"})
    assert rule == {"forge": "gitlab", "folders": [], "files": [".gitlab-ci.yml"]}


def test_gitlab_guards_the_default_file_even_where_the_base_has_no_configuration_so_none_can_be_added(fake_glab,
                                                                                                    tmp_path):
    assert ruled(fake_glab, tmp_path, {})["files"] == [".gitlab-ci.yml"]


def test_gitlab_guards_a_renamed_configuration_path_and_the_default_name_as_well(fake_glab, tmp_path):
    rule = ruled(fake_glab, tmp_path, {"ci/pipeline.yml": "include: ci/more.yml\n", "ci/more.yml": "a: 1\n"},
                 {"ci_config_path": "ci/pipeline.yml"})
    assert rule["files"] == [".gitlab-ci.yml", "ci/more.yml", "ci/pipeline.yml"] and rule["folders"] == []


@pytest.mark.parametrize("elsewhere", ["ci.yml@group/other", "ci.yml@group/other:main",
                                       "https://ci.example.com/pipeline.yml"])
def test_gitlab_takes_no_file_from_a_configuration_in_another_project_or_at_an_address(fake_glab, tmp_path, elsewhere):
    # Such a configuration is not in this repository, so no commit to it can change it, and nothing of it is
    # read; only the default name stays guarded, so that a worker cannot make one live here.
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": "include: local-only.yml\n"},
                 {"ci_config_path": elsewhere})
    assert rule["files"] == [".gitlab-ci.yml", "local-only.yml"]


@pytest.mark.parametrize("include", ["ci/a.yml", "/ci/a.yml", "[ci/a.yml]", "{local: ci/a.yml}", "{local: /ci/a.yml}",
                                     "[{local: './ci/a.yml', rules: [{if: x}]}]"])
def test_gitlab_guards_a_locally_included_file_however_the_include_is_written(fake_glab, tmp_path, include):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": f"include: {include}\n", "ci/a.yml": "a: 1\n"})
    assert rule["files"] == [".gitlab-ci.yml", "ci/a.yml"]


def test_gitlab_follows_an_include_of_an_include_and_stops_at_a_loop(fake_glab, tmp_path):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": "include: a.yml\n", "a.yml": "include: [{local: b/b.yml}]\n",
                                       "b/b.yml": "include: [a.yml, .gitlab-ci.yml, c.yml]\n"})
    assert rule["files"] == [".gitlab-ci.yml", "a.yml", "b/b.yml", "c.yml"]


def test_gitlab_follows_includes_ten_deep_and_past_that_guards_everything(fake_glab, tmp_path):
    chain = {".gitlab-ci.yml": "include: f1.yml\n", **{f"f{n}.yml": f"include: f{n + 1}.yml\n" for n in range(1, 13)}}
    rule = ruled(fake_glab, tmp_path, chain)
    assert "f10.yml" in rule["files"] and "f11.yml" not in rule["files"] and rule["folders"] == [""]


def test_a_file_ten_deep_that_includes_nothing_more_guards_nothing_more(fake_glab, tmp_path):
    chain = {".gitlab-ci.yml": "include: f1.yml\n", **{f"f{n}.yml": f"include: f{n + 1}.yml\n" for n in range(1, 10)},
             "f10.yml": "a: {script: [x]}\n"}
    assert ruled(fake_glab, tmp_path, chain)["folders"] == []


@pytest.mark.parametrize("include, folder", [("'ci/$CI_COMMIT_REF_SLUG.yml'", "ci/"), ("'$DIR/a.yml'", ""),
                                             ("'${DIR}/a.yml'", ""), ("{local: 'a/b/${X}/c.yml'}", "a/b/")])
def test_an_include_whose_path_holds_a_variable_guards_its_folder_as_a_glob_does(fake_glab, tmp_path, include, folder):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": f"include: {include}\n"})
    assert rule["folders"] == [folder] and rule["files"] == [".gitlab-ci.yml"]


@pytest.mark.parametrize("child", ["{trigger: {include: lib/a.yml}}", "{trigger: {include: {local: lib/a.yml}}}",
                                   "{trigger: {include: [{local: /lib/a.yml}, {artifact: x.yml, job: make},"
                                   " {project: g/other, file: y.yml}]}, stage: test}"])
def test_a_child_pipeline_s_local_configuration_is_followed_and_guarded(fake_glab, tmp_path, child):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": f"child: {child}\nother: {{trigger: g/downstream}}\n",
                                       "lib/a.yml": "include: lib/b.yml\n"})
    assert rule["files"] == [".gitlab-ci.yml", "lib/a.yml", "lib/b.yml"] and rule["folders"] == []


@pytest.mark.parametrize("include", ["x/../lib/a.yml", "{local: ../a.yml}"])
def test_an_include_with_a_dot_dot_part_guards_everything(fake_glab, tmp_path, include):
    assert ruled(fake_glab, tmp_path, {".gitlab-ci.yml": f"include: {include}\n"})["folders"] == [""]


def test_a_configuration_path_with_a_dot_dot_part_guards_everything(fake_glab, tmp_path):
    assert ruled(fake_glab, tmp_path, {}, {"ci_config_path": "a/../real.yml"})["folders"] == [""]


def test_a_tag_on_include_itself_is_unreadable_not_no_includes(fake_glab, tmp_path):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": "include: !mine [{local: lib/a.yml}]\n"})
    assert rule["files"] == [".gitlab-ci.yml"] and rule["folders"] == ["lib/"]


def test_a_local_that_is_not_a_string_makes_the_configuration_unreadable(fake_glab, tmp_path):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": "include: [{local: 5}]\n# local: lib/a.yml\n"})
    assert rule["folders"] == ["lib/"]


def test_a_configuration_with_a_spec_header_is_read_from_its_second_document(fake_glab, tmp_path):
    config = "spec:\n  inputs:\n    stage: {default: test}\n---\ninclude: [{local: lib/a.yml}]\n"
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": config, "lib/a.yml": "a: 1\n"})
    assert rule["files"] == [".gitlab-ci.yml", "lib/a.yml"] and rule["folders"] == []


def test_the_fallback_search_takes_a_quoted_local_path_whole(fake_glab, tmp_path):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": "include: [{local: \"my dir/a.yml\"}]\nbad: [\n"})
    assert rule["folders"] == ["my dir/"]


@pytest.mark.parametrize("state, ok", [("ok", True), ("unknown", True), ("missing", True), ("rejected", False)])
def test_only_a_rejected_login_is_a_rejection(monkeypatch, state, ok):
    lab = forge.GitLab()
    monkeypatch.setattr(lab, "login_state", lambda: state)
    assert lab._login_ok() is ok


@pytest.mark.parametrize("include, folder", [("'configs/*.yml'", "configs/"), ("{local: 'configs/**/ci.yml'}", "configs/"),
                                             ("'/a/b/*/c.yml'", "a/b/"), ("'*.yml'", ""), ("'/*.yml'", "")])
def test_gitlab_guards_the_folder_of_an_include_written_as_a_glob(fake_glab, tmp_path, include, folder):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": f"include: {include}\n"})
    assert rule["folders"] == [folder] and rule["files"] == [".gitlab-ci.yml"]


def test_gitlab_counts_only_local_includes_from_a_list_of_every_kind(fake_glab, tmp_path):
    config = """include:
  - local: ci/a.yml
  - project: group/other
    file: /templates/ci.yml
  - remote: https://ci.example.com/remote.yml
  - template: Auto-DevOps.gitlab-ci.yml
  - component: gitlab.com/group/component@1.0
  - https://ci.example.com/bare-remote.yml
  - ci/b.yml
"""
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": config, "ci/a.yml": "a: 1\n", "ci/b.yml": "b: 1\n"})
    assert rule["files"] == [".gitlab-ci.yml", "ci/a.yml", "ci/b.yml"] and rule["folders"] == []


@pytest.mark.parametrize("config", ["include:\n  - local: lib/a.yml\n  bad: [\n",
                                    "include: 5\nlocal: 'lib/a.yml'\n",
                                    "#" + "x" * (1 << 20) + "\ninclude: {local: lib/a.yml}\n"])
def test_a_gitlab_configuration_that_cannot_be_read_guards_itself_and_the_folder_of_every_local_it_names(
        fake_glab, tmp_path, config):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": config})
    assert rule["files"] == [".gitlab-ci.yml"] and rule["folders"] == ["lib/"]


@pytest.mark.parametrize("tags", ["test: !reference [.x, script]\n", "a: !custom {b: 1}\nb: !custom scalar\n",
                                  "c: !!python/object/apply:os.system [echo pwned]\n"])
def test_a_gitlab_configuration_with_tags_safe_load_does_not_know_is_still_followed_and_builds_no_object(
        fake_glab, tmp_path, tags):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": tags + "include: [{local: lib/a.yml}]\n",
                                       "lib/a.yml": "include: lib/b.yml\n"})
    assert rule["files"] == [".gitlab-ci.yml", "lib/a.yml", "lib/b.yml"] and rule["folders"] == []
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(tags)   # safe_load itself is left as it was


def test_an_unreadable_gitlab_configuration_naming_a_local_file_at_the_top_guards_that_file(fake_glab, tmp_path):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": "include: [{local: top.yml}]\nbad: [\n"})
    assert rule["files"] == [".gitlab-ci.yml", "top.yml"] and rule["folders"] == []


def test_gitlab_s_ci_rule_is_not_guessed_when_the_project_cannot_be_asked(fake_glab, tmp_path):
    fake_glab("""case "$1 $2" in "auth status") exit 0;; *) echo '[]';; esac\n""")   # a list, not a project
    clone, base = based(tmp_path, {".gitlab-ci.yml": "a: 1\n"})
    slept: list = []
    with pytest.raises(Fault) as caught:
        forge.GitLab(sleep=slept.append).ci_rule("g/p", clone, base)
    assert caught.value.kind == "forge_unreachable" and slept == [30, 120, 300]


def test_github_and_local_guard_github_s_workflows_and_actions(tmp_path):
    rule = {"forge": "github", "folders": [".github/workflows/", ".github/actions/"], "files": []}
    assert forge.GitHub().ci_rule("o/r", tmp_path, "0" * 40) == rule
    assert forge.Local().ci_rule("/x/origin.git", tmp_path, "0" * 40) == rule


def test_gitlab_says_whether_glab_is_there_and_logged_in_to_the_host(fake_glab, tmp_path, monkeypatch):
    log = fake_glab("""case "$1 $2" in "auth status") exit 0;; esac\n""")
    assert forge.GitLab(host="gitlab.example.com").login_state() == "ok"
    assert log.read_text().splitlines() == ["auth status --hostname gitlab.example.com"]
    fake_glab("""exit 1\n""")
    assert forge.GitLab().login_state() == "rejected"
    fake_glab("""sleep 5\n""")
    assert forge.GitLab(timeout=0.2).login_state() == "unknown"
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    assert forge.GitLab().login_state() == "missing"


@pytest.mark.parametrize("reply", ["garbage", '{"message": "403 Forbidden"}', MR.replace('"iid": 7', '"iid": 8'), "[]"])
def test_gitlab_s_reply_to_a_rewrite_that_is_not_the_merge_request_is_an_unreachable_forge(fake_glab, slept, reply):
    fake_glab(f"""case "$1 $2 $5" in
  "auth status "*) exit 0;;
  *GET) echo '[{MR}]';;
  *PUT) echo '{reply}';;
esac\n""")
    with pytest.raises(Fault) as caught:
        forge.GitLab(sleep=slept.append).pull_request("g/p", "b", "main", "t", "body")
    assert caught.value.kind == "forge_unreachable" and slept == [30, 120, 300]


def test_a_rewrite_reaches_glab_as_exactly_these_arguments_with_no_input_and_no_debug(monkeypatch):
    asked: list = []
    monkeypatch.setenv("GLAB_DEBUG_HTTP", "1")

    def fake(args, **kwargs):
        asked.append((args, kwargs))
        found = MR.replace("gitlab.com", "gitlab.example.com")
        return forge.subprocess.CompletedProcess(args, 0, (f"[{found}]" if "GET" in args else found).encode(), b"")

    monkeypatch.setattr(forge.subprocess, "run", fake)
    forge.GitLab(sleep=lambda seconds: pytest.fail("retried"), host="gitlab.example.com").pull_request("g/p", "b", "main", "t", "body")
    (args, kwargs) = asked[1]
    assert args[:7] == ["glab", "api", "--hostname", "gitlab.example.com", "-X", "PUT", "projects/g%2Fp/merge_requests/7"]
    assert args[7] == "--input" and args[9:] == ["-H", "Content-Type: application/json"] and len(args) == 11
    for _, kwargs in asked:
        assert kwargs["stdin"] is forge.subprocess.DEVNULL and "GLAB_DEBUG_HTTP" not in kwargs["env"]


def test_a_failed_glab_call_keeps_only_the_last_300_characters_of_what_it_said(fake_glab):
    fake_glab(f"""printf '%s%s' '{"x" * 700}' '{"y" * 300}' >&2; exit 1\n""")
    with pytest.raises(forge.Unreachable) as caught:
        forge.GitLab().read_file("g/p", "main", "there")
    assert str(caught.value).endswith("y" * 300) and "x" not in str(caught.value)


@pytest.mark.parametrize("said", ["dial tcp 10.0.404.1: i/o timeout", "glab: 404 Not Found (HTTP 404)"])
def test_an_error_that_is_not_a_missing_file_is_not_taken_for_one(fake_glab, said):
    fake_glab(f"""echo '{said}' >&2; exit 1\n""")
    with pytest.raises(forge.Unreachable):
        forge.GitLab().read_file("g/p", "main", "there")


@pytest.mark.parametrize("path", ["..", ".", "a/../b", "a//b", "", "./a", "a/"])
def test_gitlab_will_not_read_a_file_path_that_is_not_plain(fake_glab, path):
    log = fake_glab("""echo x\n""")
    with pytest.raises(forge.Unreachable, match="not a plain path"):
        forge.GitLab().read_file("g/p", "main", path)
    assert not log.exists()


def test_no_answer_to_whether_the_login_is_good_is_not_a_rejection(fake_glab):
    fake_glab("""sleep 5\n""")
    assert forge.GitLab(timeout=0.2)._login_ok() is True


@pytest.mark.parametrize("draft, found", [("true", True), ("false", False), ('"yes"', False)])
def test_gitlab_reads_whether_a_found_merge_request_is_a_draft(monkeypatch, draft, found):
    lab = forge.GitLab()
    monkeypatch.setattr(lab, "_api", lambda *args, **kwargs: f"[{MR.replace('false', draft)}]".encode())
    assert lab._find("g/p", "b")["draft"] is found


def test_a_two_document_configuration_that_is_not_a_spec_header_is_unreadable_and_guards_its_locals(fake_glab, tmp_path):
    config = "include: [{local: lib/a.yml}]\n---\ntest: {script: [x]}\n"
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": config, "lib/a.yml": "a: 1\n"})
    assert rule["files"] == [".gitlab-ci.yml"] and rule["folders"] == ["lib/"]


def test_an_include_with_a_variable_before_a_glob_is_cut_at_the_first(fake_glab, tmp_path):
    assert ruled(fake_glab, tmp_path, {".gitlab-ci.yml": "include: 'a/$X/*.yml'\n"})["folders"] == ["a/"]


def test_a_child_pipeline_include_that_cannot_be_read_makes_the_configuration_unreadable(fake_glab, tmp_path):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": "child: {trigger: {include: 5}}\n# local: lib/a.yml\n"})
    assert rule["folders"] == ["lib/"]


def test_an_unreadable_configuration_naming_a_local_with_a_dot_dot_part_guards_everything(fake_glab, tmp_path):
    rule = ruled(fake_glab, tmp_path, {".gitlab-ci.yml": "include: [{local: x/../lib/a.yml}]\nbad: [\n"})
    assert rule["folders"] == [""]


def test_an_unreadable_file_at_the_depth_limit_guards_everything(fake_glab, tmp_path):
    chain = {".gitlab-ci.yml": "include: f1.yml\n", **{f"f{n}.yml": f"include: f{n + 1}.yml\n" for n in range(1, 10)},
             "f10.yml": "bad: [\n"}
    assert ruled(fake_glab, tmp_path, chain)["folders"] == [""]


def test_glab_s_login_is_asked_without_its_switch_for_printing_requests(monkeypatch):
    asked: list = []
    monkeypatch.setenv("GLAB_DEBUG_HTTP", "1")
    monkeypatch.setattr(forge.subprocess, "run",
                        lambda args, **kwargs: asked.append(kwargs) or forge.subprocess.CompletedProcess(args, 0))
    assert forge.GitLab().login_state() == "ok" and "GLAB_DEBUG_HTTP" not in asked[0]["env"]


def test_a_dot_in_the_host_is_matched_as_a_dot_in_an_address_gitlab_gives(fake_glab, slept):
    reply = '{"iid": 3, "web_url": "https://gitlabxexample.com/g/p/-/merge_requests/3"}'
    fake_glab(f"""case "$5 $6" in "GET "*) echo '[]';; "POST "*) echo '{reply}';; esac\n""")
    with pytest.raises(forge.ForgeError):
        forge.GitLab(sleep=slept.append, host="gitlab.example.com").pull_request("g/p", "b", "main", "t", "body")


COMMIT = "a" * 40
PIPE = '{"id": 5, "status": "running", "web_url": "https://gitlab.com/g/p/-/pipelines/5"}'
SKIPPED = '{"id": 4, "status": "skipped", "web_url": "https://gitlab.com/g/p/-/pipelines/4"}'
LOOK = f"GET projects/g%2Fp/pipelines?sha={COMMIT}&per_page=100"
OPEN = "GET projects/g%2Fp/merge_requests?"
ON_MR = "POST projects/g%2Fp/merge_requests/7/pipelines"
ON_BRANCH = "POST projects/g%2Fp/pipeline?ref=ticket%2FT-001-1"


def piped(fake_glab, script: str, slept, rule="on_pass", **kwargs):
    log = fake_glab(script)
    found = forge.GitLab(sleep=slept.append, pipelines=rule, **kwargs).pipeline_for("g/p", "ticket/T-001-1", COMMIT)
    return found, (log.read_text().splitlines() if log.exists() else [])


def test_a_pipeline_the_merge_request_started_is_found_and_none_is_started_again(fake_glab, slept):
    found, said = piped(fake_glab, f"""case "$5 $6" in "{LOOK}") echo '[{SKIPPED}, {PIPE}]';; *) exit 1;; esac\n""",
                        slept)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": False}
    assert said == [f"api --hostname gitlab.com -X {LOOK}"] and slept == []


def test_with_only_a_skipped_pipeline_one_is_started_on_the_merge_request(fake_glab, slept):
    found, said = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") echo '[{SKIPPED}]';;
  "{OPEN}"*) echo '[{MR}]';;
  "{ON_MR}") echo '{PIPE}';;
  *) exit 1;;
esac\n""", slept)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True}
    assert slept == [2, 2] and [line.split()[4] for line in said] == ["GET", "GET", "GET", "GET", "POST"]
    assert said[-1] == f"api --hostname gitlab.com -X {ON_MR}"


def test_a_pipeline_found_on_the_second_look_is_not_started_again(fake_glab, slept, tmp_path):
    count = tmp_path / "looks"
    found, said = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") echo x >> {count}; if [ "$(wc -l < {count})" -ge 2 ]; then echo '[{PIPE}]'; else echo '[]'; fi;;
  *) exit 1;;
esac\n""", slept)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": False} and slept == [2]
    assert not any("POST" in line for line in said)


def test_with_no_open_merge_request_a_pipeline_is_started_on_the_branch(fake_glab, slept):
    found, said = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}"|"{OPEN}"*) echo '[]';;
  "{ON_BRANCH}") echo '{PIPE}';;
  *) exit 1;;
esac\n""", slept)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True}
    assert said[-1] == f"api --hostname gitlab.com -X {ON_BRANCH}" and not any(ON_MR in line for line in said)


def test_a_merge_request_pipeline_refused_is_started_on_the_branch_instead(fake_glab, slept):
    found, said = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") echo '[]';;
  "{OPEN}"*) echo '[{MR}]';;
  "{ON_MR}") echo 'glab: 400 Bad request (HTTP 400)' >&2; exit 1;;
  "{ON_BRANCH}") echo '{PIPE}';;
esac\n""", slept)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True}
    assert [line.split()[-1] for line in said[-2:]] == [ON_MR.split()[1], ON_BRANCH.split()[1]]


@pytest.mark.parametrize("refusal", ["glab: 400 secret words from the forge (HTTP 400)",
                                     "glab: 403 Forbidden - pipelines are disabled (HTTP 403)"])
def test_a_pipeline_that_cannot_be_started_says_so_in_airlock_s_own_words_and_raises_nothing(fake_glab, slept, refusal):
    found, _ = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") echo '[]';;
  "{OPEN}"*) echo '[{MR}]';;
  *) echo '{refusal}' >&2; exit 1;;
esac\n""", slept)
    assert found == {"url": None, "why": forge.PIPELINE_WHY["refused"]}
    assert "secret" not in found["why"] and "403" not in found["why"]


@pytest.mark.parametrize("answer", ["not json", "{}", "[1]", '[{"status": 1}]', '[{"status": "running", "web_url": 5}]',
                                    '[{"status": "running"}]', '[{"web_url": "https://gitlab.com/x"}]',
                                    '[{"status": "running", "web_url": "https://elsewhere.example/x"}]',
                                    '[{"id": "5", "status": "running"}]', '[{"id": true, "status": "running"}]',
                                    '[{"id": 0, "status": "running"}]'])
def test_a_look_that_cannot_be_read_says_so_and_starts_nothing(fake_glab, slept, answer):
    found, said = piped(fake_glab, f"""case "$5 $6" in "{LOOK}") echo '{answer}';; *) exit 1;; esac\n""", slept)
    assert found == {"url": None, "why": forge.PIPELINE_WHY["unasked"]}
    assert not any("POST" in line for line in said)


@pytest.mark.parametrize("answer", ["not json", "[]", '{"web_url": 5}', '{"status": "running"}',
                                    '{"web_url": "https://elsewhere.example/p/5"}', '{"id": -5}', '{"id": "5"}'])
def test_a_start_whose_answer_cannot_be_read_says_so(fake_glab, slept, answer):
    found, said = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") echo '[]';;
  "{OPEN}"*) echo '[{MR}]';;
  *) echo '{answer}';;
esac\n""", slept)
    assert found == {"url": None, "why": forge.PIPELINE_WHY["unread"]}
    assert [line.split()[4] for line in said].count("POST") == 2


def test_a_look_that_times_out_says_so_and_raises_nothing(fake_glab, slept):
    found, _ = piped(fake_glab, """exec sleep 5\n""", slept, timeout=0.2)
    assert found == {"url": None, "why": forge.PIPELINE_WHY["unasked"]}


def test_without_glab_a_pipeline_says_so_and_raises_nothing(monkeypatch, tmp_path, slept):
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    assert forge.GitLab(sleep=slept.append).pipeline_for("g/p", "b", COMMIT) == {
        "url": None, "why": forge.PIPELINE_WHY["unasked"]}


def test_an_unreadable_merge_request_list_still_starts_one_on_the_branch(fake_glab, slept):
    found, _ = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") echo '[]';;
  "{OPEN}"*) echo 'garbage';;
  "{ON_BRANCH}") echo '{PIPE}';;
  *) exit 1;;
esac\n""", slept)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True}


@pytest.mark.parametrize("rule", ["skip", "run"])
def test_no_pipeline_is_looked_for_or_started_under_skip_or_run(fake_glab, slept, rule):
    found, said = piped(fake_glab, """echo '[]'\n""", slept, rule=rule)
    assert found is None and said == [] and slept == []


def test_the_reasons_a_pipeline_was_not_started_are_a_closed_list_of_plain_words():
    assert set(forge.PIPELINE_WHY) == {"unasked", "refused", "unread"}
    assert all(each and "\n" not in each and "(" not in each for each in forge.PIPELINE_WHY.values())


def test_github_and_local_start_no_pipeline(tmp_path):
    assert forge.GitHub().pipeline_for("o/r", "b", COMMIT) is None
    assert forge.Local().pipeline_for(str(tmp_path), "b", COMMIT) is None



def counted_looks(tmp_path, then: str, after: int = 3) -> str:
    """A look that answers [] for its first `after` calls and `then` from there on."""
    count = tmp_path / "looks"
    return (f"""echo x >> {count}; if [ "$(wc -l < {count})" -gt {after} ]; then echo '{then}'; else echo '[]'; fi""")


@pytest.mark.parametrize("lost", ["echo '{\"status\": \"created\"}'", "echo 'glab: 502 Bad Gateway (HTTP 502)' >&2; exit 1",
                                  "echo 'dial tcp: connection reset by peer' >&2; exit 1", "exec sleep 5"])
def test_a_merge_request_pipeline_whose_answer_was_lost_is_looked_for_before_any_other_is_started(fake_glab, slept,
                                                                                                tmp_path, lost):
    found, said = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") {counted_looks(tmp_path, f"[{PIPE}]")};;
  "{OPEN}"*) echo '[{MR}]';;
  "{ON_MR}") {lost};;
  *) exit 1;;
esac\n""", slept, timeout=1)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True}
    assert not any(ON_BRANCH in line for line in said) and said[-1] == f"api --hostname gitlab.com -X {LOOK}"


def test_a_merge_request_pipeline_whose_answer_was_lost_and_cannot_then_be_looked_for_starts_nothing_more(fake_glab,
                                                                                                       slept, tmp_path):
    found, said = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") {counted_looks(tmp_path, "garbage")};;
  "{OPEN}"*) echo '[{MR}]';;
  "{ON_MR}") echo 'not json';;
  *) exit 1;;
esac\n""", slept)
    assert found == {"url": None, "why": forge.PIPELINE_WHY["unread"]}
    assert not any(ON_BRANCH in line for line in said)


def test_a_merge_request_pipeline_whose_answer_was_lost_and_then_not_found_is_started_on_the_branch(fake_glab, slept):
    found, said = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") echo '[]';;
  "{OPEN}"*) echo '[{MR}]';;
  "{ON_MR}") echo 'not json';;
  "{ON_BRANCH}") echo '{PIPE}';;
esac\n""", slept)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True}
    assert [line.split()[-1] for line in said[-3:]] == [ON_MR.split()[1], LOOK.split()[1], ON_BRANCH.split()[1]]


def test_a_merge_request_pipeline_gitlab_refused_goes_straight_to_the_branch_with_no_further_look(fake_glab, slept):
    _, said = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") echo '[]';;
  "{OPEN}"*) echo '[{MR}]';;
  "{ON_MR}") echo 'glab: 400 Bad request (HTTP 400)' >&2; exit 1;;
  "{ON_BRANCH}") echo '{PIPE}';;
esac\n""", slept)
    assert [line.split()[-1] for line in said].count(LOOK.split()[1]) == 3


@pytest.mark.parametrize("web_url", ["https://gitlab.com/x)[click](https://evil.example/)", "https://evil.example/p/5",
                                     None])
def test_a_pipeline_s_address_is_airlock_s_own_built_from_its_number_never_gitlab_s_text(fake_glab, slept, web_url):
    record = json.dumps({"id": 5, "status": "running", "web_url": web_url})
    found, _ = piped(fake_glab, f"""case "$5 $6" in "{LOOK}") echo '[{record}]';; *) exit 1;; esac\n""", slept)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": False}
    found, _ = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}"|"{OPEN}"*) echo '[]';;
  "{ON_BRANCH}") echo '{record}';;
esac\n""", slept)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True}


def test_a_nested_project_s_pipeline_address_holds_its_full_path(fake_glab, slept):
    fake_glab(f"""echo '[{PIPE}]'\n""")
    found = forge.GitLab(sleep=slept.append, host="gitlab.example.com").pipeline_for("g/sub/p", "b", COMMIT)
    assert found == {"url": "https://gitlab.example.com/g/sub/p/-/pipelines/5", "started": False}


@pytest.mark.parametrize("status", ["failed", "pending", "canceled", "manual", "success", "created"])
def test_a_pipeline_in_any_state_but_skipped_counts_as_one_that_has_run(fake_glab, slept, status):
    record = PIPE.replace('"running"', f'"{status}"')
    found, said = piped(fake_glab, f"""case "$5 $6" in "{LOOK}") echo '[{record}]';; *) exit 1;; esac\n""", slept)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": False} and len(said) == 1


def test_a_look_that_fails_once_is_tried_again_and_what_it_finds_then_counts(fake_glab, slept, tmp_path):
    count = tmp_path / "looks"
    found, said = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") echo x >> {count}; if [ "$(wc -l < {count})" -ge 2 ]; then echo '[{PIPE}]'; else exit 1; fi;;
  *) exit 1;;
esac\n""", slept)
    assert found == {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": False} and slept == [2]


def test_a_pipeline_raises_nothing_whatever_running_glab_raises(monkeypatch, slept):
    def refused(*args, **kwargs):
        raise PermissionError("glab is not executable")
    monkeypatch.setattr(forge.subprocess, "run", refused)
    assert forge.GitLab(sleep=slept.append).pipeline_for("g/p", "b", COMMIT) == {
        "url": None, "why": forge.PIPELINE_WHY["unasked"]}



@pytest.mark.parametrize("url, ok", [("https://gitlab.example.com/g/sub/p/-/pipelines/5", True),
                                     ("https://gitlab.example.com/g/sub/p/-/pipelines/05", False),
                                     ("https://gitlab.example.com/g/sub/p/-/pipelines/5/x", False),
                                     ("https://gitlab.example.com/g/sub/q/-/pipelines/5", False),
                                     ("https://gitlabxexample.com/g/sub/p/-/pipelines/5", False),
                                     ("http://gitlab.example.com/g/sub/p/-/pipelines/5", False), (5, False), (None, False)])
def test_only_an_address_airlock_makes_for_the_project_s_pipeline_is_taken_for_one(url, ok):
    assert forge.GitLab(host="gitlab.example.com").pipeline_address("g/sub/p", url) is ok
    assert forge.Local().pipeline_address("g/sub/p", url) is False


def test_a_start_that_cannot_run_glab_raises_nothing(monkeypatch, slept):
    def run(args, **kwargs):
        if "POST" in args:
            raise PermissionError("glab is not executable")
        return forge.subprocess.CompletedProcess(args, 0, f"[{MR}]".encode() if "merge_requests?" in args[-1] else b"[]",
                                                 b"")
    monkeypatch.setattr(forge.subprocess, "run", run)
    assert forge.GitLab(sleep=slept.append).pipeline_for("g/p", "b", COMMIT) == {
        "url": None, "why": forge.PIPELINE_WHY["refused"]}


def test_a_refusal_is_told_by_the_status_glab_ends_on_not_one_quoted_before_it(fake_glab, slept):
    _, said = piped(fake_glab, f"""case "$5 $6" in
  "{LOOK}") echo '[]';;
  "{OPEN}"*) echo '[{MR}]';;
  "{ON_MR}") echo 'glab: upstream said (HTTP 404) (HTTP 502)' >&2; exit 1;;
  "{ON_BRANCH}") echo '{PIPE}';;
esac\n""", slept)
    looks = [line.split()[-1] for line in said].count(LOOK.split()[1])
    assert looks == 4 and said[-1] == f"api --hostname gitlab.com -X {ON_BRANCH}"   # looked again: a 502 may have made one


# pipelines: gate: the calls the pipeline stage makes. Each raises Unreachable when GitLab cannot be asked or read;
# the stage turns that into a stop for a person.
GATE_PIPE = f'{{"id": 9, "sha": "{COMMIT}", "status": "created"}}'
JOBS = "GET projects/g%2Fp/pipelines/9/jobs?scope%5B%5D=failed&per_page=100&page=1"


def gated(fake_glab, script: str, slept):
    log = fake_glab(script)
    return forge.GitLab(sleep=slept.append, pipelines="gate"), log


NONE_OPEN = f"""  "{OPEN}"*) echo '[]';;\n"""
ONE_OPEN = f"""  "{OPEN}"*) echo '[{MR}]';;\n"""
MR_HEAD = '{"id": 9, "sha": "' + COMMIT + '", "ref": "refs/merge-requests/7/head", "status": "created"}'
MR_MERGED = '{"id": 9, "sha": "' + "c" * 40 + '", "ref": "refs/merge-requests/7/merge", "status": "created"}'
MR_SELF = "GET projects/g%2Fp/merge_requests/7"


def test_with_no_open_merge_request_a_branch_pipeline_is_started_for_the_tickets_branch(fake_glab, slept):
    lab, log = gated(fake_glab, f"""case "$5 $6" in
{NONE_OPEN}  "{ON_BRANCH}") echo '{GATE_PIPE}';;
  *) exit 1;;
esac\n""", slept)
    assert lab.start_gate_pipeline("g/p", "ticket/T-001-1", COMMIT) == forge.Gated(9, "branch")
    said = log.read_text().splitlines()
    assert len(said) == 2 and said[0].startswith(f"api --hostname gitlab.com -X {OPEN}")
    assert said[1] == f"api --hostname gitlab.com -X {ON_BRANCH}"


def test_with_an_open_merge_request_its_pipeline_is_started_and_no_branch_pipeline(fake_glab, slept):
    lab, log = gated(fake_glab, f"""case "$5 $6" in
{ONE_OPEN}  "{ON_MR}") echo '{MR_HEAD}';;
  *) exit 1;;
esac\n""", slept)
    assert lab.start_gate_pipeline("g/p", "ticket/T-001-1", COMMIT) == forge.Gated(9, "merge_request")
    said = log.read_text().splitlines()
    assert said[-1] == f"api --hostname gitlab.com -X {ON_MR}" and not any(ON_BRANCH in line for line in said)


def test_a_project_whose_rules_refuse_branch_pipelines_while_a_merge_request_is_open_still_gets_one(fake_glab,
                                                                                                    slept):
    # GitLab's recommended workflow rules: a branch pipeline is refused while the branch has an open merge request.
    lab, _ = gated(fake_glab, f"""case "$5 $6" in
{ONE_OPEN}  "{ON_MR}") echo '{MR_HEAD}';;
  "{ON_BRANCH}") echo 'glab: 400 {{base: [Pipeline will not run for the selected trigger.]}} (HTTP 400)' >&2; exit 1;;
  *) exit 1;;
esac\n""", slept)
    assert lab.start_gate_pipeline("g/p", "ticket/T-001-1", COMMIT) == forge.Gated(9, "merge_request")


def test_a_merged_results_pipeline_whose_merge_request_head_is_the_tip_is_judged(fake_glab, slept):
    lab, log = gated(fake_glab, f"""case "$5 $6" in
{ONE_OPEN}  "{ON_MR}") echo '{MR_MERGED}';;
  "{MR_SELF}") echo '{{"iid": 7, "sha": "{COMMIT}"}}';;
  *) exit 1;;
esac\n""", slept)
    assert lab.start_gate_pipeline("g/p", "ticket/T-001-1", COMMIT) == forge.Gated(9, "merged_result")
    assert log.read_text().splitlines()[-1] == f"api --hostname gitlab.com -X {MR_SELF}"


@pytest.mark.parametrize("answer, head", [
    (MR_MERGED, "b" * 40),                                  # merged results, but the merge request's head moved
    (MR_HEAD.replace(COMMIT, "b" * 40), COMMIT),            # the merge request's own pipeline, for another commit
    (MR_HEAD.replace("/7/", "/8/"), COMMIT),                # another merge request's
    (MR_HEAD.replace("refs/merge-requests/7/head", "ticket/T-001-1"), COMMIT),
    (MR_MERGED.replace("/merge\"", "/train\""), COMMIT),   # a merge train's: out of scope
])
def test_a_merge_request_pipeline_that_is_not_for_the_tip_is_not_judged(fake_glab, slept, answer, head):
    lab, _ = gated(fake_glab, f"""case "$5 $6" in
{ONE_OPEN}  "{ON_MR}") echo '{answer}';;
  "{MR_SELF}") echo '{{"iid": 7, "sha": "{head}"}}';;
  *) exit 1;;
esac\n""", slept)
    with pytest.raises(forge.Unreachable):
        lab.start_gate_pipeline("g/p", "ticket/T-001-1", COMMIT)


@pytest.mark.parametrize("opened, kind", [(NONE_OPEN, "branch"), (ONE_OPEN, "merge_request")])
@pytest.mark.parametrize("refusal", ["glab: 400 Reference not found (HTTP 400)",
                                     "glab: 400 {base: [No stages / jobs for this pipeline.]} (HTTP 400)"])
def test_a_pipeline_gitlab_will_not_start_gives_no_number_and_the_kind_asked_for(fake_glab, slept, opened, kind,
                                                                                refusal):
    lab, _ = gated(fake_glab, f"""case "$5 $6" in
{opened}  *) echo '{refusal}' >&2; exit 1;;
esac\n""", slept)
    assert lab.start_gate_pipeline("g/p", "ticket/T-001-1", COMMIT) == forge.Gated(None, kind)


@pytest.mark.parametrize("opened", [NONE_OPEN, ONE_OPEN])
@pytest.mark.parametrize("answer", ["glab: 502 Bad gateway (HTTP 502)", "glab: connection refused",
                                    "glab: 401 Unauthorized (HTTP 401)", "glab: 403 Forbidden (HTTP 403)",
                                    "glab: 429 Too Many Requests (HTTP 429)"])
def test_a_pipeline_start_with_no_plain_answer_is_unreachable(fake_glab, slept, opened, answer):
    lab, _ = gated(fake_glab, f"""case "$5 $6" in
{opened}  *) echo '{answer}' >&2; exit 1;;
esac\n""", slept)
    with pytest.raises(forge.Unreachable):
        lab.start_gate_pipeline("g/p", "ticket/T-001-1", COMMIT)


def test_merge_requests_that_cannot_be_listed_start_no_pipeline_and_are_unreachable(fake_glab, slept):
    lab, log = gated(fake_glab, f"""case "$5 $6" in "{OPEN}"*) echo 'x';; *) echo '{GATE_PIPE}';; esac\n""", slept)
    with pytest.raises(forge.Unreachable):
        lab.start_gate_pipeline("g/p", "ticket/T-001-1", COMMIT)
    assert not any("POST" in line for line in log.read_text().splitlines())


@pytest.mark.parametrize("answer", ['{"id": 9, "sha": "' + "b" * 40 + '"}', '{"sha": "' + COMMIT + '"}', "[]", "x"])
def test_a_pipeline_started_for_another_commit_or_unreadable_is_unreachable(fake_glab, slept, answer):
    lab, _ = gated(fake_glab, f"""case "$5 $6" in
{NONE_OPEN}  *) echo '{answer}';;
esac\n""", slept)
    with pytest.raises(forge.Unreachable):
        lab.start_gate_pipeline("g/p", "ticket/T-001-1", COMMIT)


@pytest.mark.parametrize("status, state", [
    ("success", "success"), ("failed", "failed"), ("canceled", "canceled"), ("skipped", "skipped"),
    ("running", "running"), ("pending", "queued"), ("created", "queued"), ("manual", "queued"),
    ("waiting_for_resource", "queued"), ("preparing", "queued"), ("scheduled", "queued"),
])
def test_a_pipelines_state_is_read_against_a_fixed_list(fake_glab, slept, status, state):
    lab, log = gated(fake_glab, f"""echo '{{"id": 9, "status": "{status}"}}'\n""", slept)
    assert lab.pipeline_state("g/p", 9) == state
    assert log.read_text().splitlines() == ["api --hostname gitlab.com -X GET projects/g%2Fp/pipelines/9"]


def test_a_pipeline_gitlab_no_longer_has_is_gone(fake_glab, slept):
    lab, _ = gated(fake_glab, """echo 'glab: 404 Not found (HTTP 404)' >&2; exit 1\n""", slept)
    assert lab.pipeline_state("g/p", 9) == "gone"


@pytest.mark.parametrize("answer", ['{"id": 9, "status": "exploded"}', '{"id": 9}', "[]", "not json"])
def test_a_pipelines_state_that_cannot_be_read_is_unreachable(fake_glab, slept, answer):
    lab, _ = gated(fake_glab, f"""echo '{answer}'\n""", slept)
    with pytest.raises(forge.Unreachable):
        lab.pipeline_state("g/p", 9)


def test_only_failed_jobs_are_listed_in_pipeline_order_with_their_name_and_stage(fake_glab, slept):
    listed = ('[{"id": 31, "name": "test: unit", "stage": "test", "status": "failed", "web_url": "x"},'
              ' {"id": 30, "name": "lint", "stage": "check", "status": "failed"},'
              ' {"id": 32, "name": "deploy", "stage": "release", "status": "success"}]')
    lab, log = gated(fake_glab, f"""case "$5 $6" in "{JOBS}") echo '{listed}';; *) exit 1;; esac\n""", slept)
    assert lab.failed_jobs("g/p", 9) == [forge.Job(30, "lint", "check"), forge.Job(31, "test: unit", "test")]


@pytest.mark.parametrize("answer", ['{"id": 1}', '[{"id": "x", "name": "a", "stage": "b", "status": "failed"}]',
                                    '[{"id": 1, "name": 5, "stage": "b", "status": "failed"}]',
                                    '[{"id": 1, "name": "a", "status": "failed"}]', "nope"])
def test_failed_jobs_that_cannot_be_read_are_unreachable(fake_glab, slept, answer):
    lab, _ = gated(fake_glab, f"""echo '{answer}'\n""", slept)
    with pytest.raises(forge.Unreachable):
        lab.failed_jobs("g/p", 9)


def test_a_job_trace_is_read_as_bytes_and_only_its_tail_is_kept(fake_glab, slept, tmp_path):
    (tmp_path / "trace").write_bytes(b"\x1b[31mfirst\xff\n" + b"x" * 5000 + b"\nlast line\n")
    lab, log = gated(fake_glab, f"""case "$5 $6" in "GET projects/g%2Fp/jobs/30/trace") cat {tmp_path / 'trace'};;
  *) exit 1;; esac\n""", slept)
    tail, whole = lab.job_trace("g/p", 30, 100)
    assert len(tail) == 100 and tail.endswith(b"x\nlast line\n") and not whole
    tail, whole = lab.job_trace("g/p", 30, 10_000)
    assert tail.startswith(b"\x1b[31mfirst\xff\n") and whole


def test_no_artifact_is_ever_fetched():
    import ast
    tree = ast.parse(Path(forge.__file__).read_text())
    docstrings = {id(each.body[0].value) for each in ast.walk(tree)
                  if isinstance(each, (ast.Module, ast.ClassDef, ast.FunctionDef)) and each.body
                  and isinstance(each.body[0], ast.Expr) and isinstance(each.body[0].value, ast.Constant)}
    # No address the forge asks for names an artifact: the host never fetches a file a worker's code made.
    texts = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)
             and id(node) not in docstrings]
    assert texts and not any("artifact" in text.lower() for text in texts)


def test_failed_jobs_are_read_page_by_page(fake_glab, slept, tmp_path):
    full = "[" + ", ".join(f'{{"id": {n}, "name": "j{n}", "stage": "s", "status": "failed"}}' for n in range(1, 101)) + "]"
    (tmp_path / "page1").write_text(full)
    lab, log = gated(fake_glab, f"""case "$6" in
  *page=1) cat {tmp_path / 'page1'};;
  *page=2) echo '[{{"id": 500, "name": "last", "stage": "s", "status": "failed"}}]';;
  *) exit 1;; esac\n""", slept)
    jobs = lab.failed_jobs("g/p", 9)
    assert len(jobs) == 101 and jobs[-1] == forge.Job(500, "last", "s")
    assert len(log.read_text().splitlines()) == 2


def test_a_pipeline_with_more_failed_jobs_than_can_be_read_is_unreachable(fake_glab, slept, tmp_path):
    full = "[" + ", ".join(f'{{"id": {n}, "name": "j", "stage": "s", "status": "failed"}}' for n in range(1, 101)) + "]"
    (tmp_path / "page").write_text(full)
    lab, _ = gated(fake_glab, f"cat {tmp_path / 'page'}\n", slept)
    with pytest.raises(forge.Unreachable):
        lab.failed_jobs("g/p", 9)
