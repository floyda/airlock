import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from airlock_engine import gitio
from engine_helpers import git


@pytest.fixture
def clone(project, tmp_path):
    dest = tmp_path / "clone.git"
    gitio.git("clone", "--quiet", "--bare", str(project / "origin.git"), str(dest))
    return dest


def work(clone, tmp_path, name="work", branch="main"):
    """A working copy on the branch, as a worker's sandbox makes one: one branch, no remote, an identity."""
    copy = tmp_path / name
    gitio.git("clone", "--quiet", "--no-local", "--single-branch", "--branch", branch, str(clone), str(copy))
    gitio.git("remote", "remove", "origin", cwd=copy)
    gitio.git("config", "user.name", "airlock worker", cwd=copy)
    gitio.git("config", "user.email", "worker@example.invalid", cwd=copy)
    return copy


def test_a_failing_git_command_is_an_error_with_its_last_words(tmp_path):
    with pytest.raises(gitio.GitError, match="rev-parse failed"):
        gitio.git("rev-parse", "HEAD", cwd=tmp_path)


def objects(repo):
    """Every object in a repository's store, reachable or not."""
    return set(git(repo, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)").split())


def test_a_tree_or_one_folder_of_it_is_exported_without_git(clone, tmp_path):
    base = gitio.rev(clone, "main")
    gitio.export(clone, base, "", tmp_path / "all")
    gitio.export(clone, base, "spec", tmp_path / "spec")
    assert sorted(p.name for p in (tmp_path / "all").iterdir()) == ["build.sh", "spec"]
    assert [p.name for p in (tmp_path / "spec").iterdir()] == ["SPEC.md"]
    with pytest.raises(gitio.GitError):
        gitio.export(clone, base, "nowhere", tmp_path / "none")


@pytest.mark.parametrize("link, target", [(".venv/bin/python3", "/usr/bin/python3"), ("up", "../../outside")])
def test_a_commit_with_a_link_out_of_its_tree_cannot_be_exported_and_the_link_is_named(clone, tmp_path, link, target):
    copy = work(clone, tmp_path)
    (copy / link).parent.mkdir(parents=True, exist_ok=True)
    (copy / link).symlink_to(target)
    git(copy, "add", link)
    git(copy, "commit", "-q", "-m", "link")
    commit = take(clone, copy)
    with pytest.raises(gitio.Unexportable) as caught:
        gitio.export(clone, commit, "", tmp_path / "out")
    assert str(caught.value) == f"{link} is a link to a path outside the repository"
    assert isinstance(caught.value, gitio.GitError)


def test_a_new_commit_is_fetched_and_the_branch_moved_only_when_told(clone, tmp_path):
    copy = work(clone, tmp_path)
    before = gitio.rev(clone, "main")
    (copy / "a.txt").write_text("a")
    git(copy, "add", "a.txt")
    git(copy, "commit", "-q", "-m", "a")
    after = take(clone, copy)
    assert after == git(copy, "rev-parse", "HEAD") != before
    assert gitio.rev(clone, "main") == before
    assert gitio.is_ancestor(clone, before, after) and not gitio.is_ancestor(clone, after, before)
    gitio.set_branch(clone, "ticket/T-001-1", after)
    assert gitio.rev(clone, "ticket/T-001-1") == after


@pytest.fixture
def victim(tmp_path):
    """Another repository on the host, with a commit the clone has never seen."""
    root = tmp_path / "victim"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "v@example.invalid")
    git(root, "config", "user.name", "v")
    (root / "SECRET.txt").write_text("secret")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "secret")
    return root


def knows(clone, commit):
    return gitio.git("cat-file", "-t", commit, cwd=clone) if _has(clone, commit) else None


def _has(clone, commit):
    return subprocess.run(["git", "cat-file", "-e", commit], cwd=clone, capture_output=True).returncode == 0


def take(clone, copy):
    """The copy's HEAD in the clone, as the engine takes a worker's: through a bundle of what main lacks."""
    file = copy.parent / f"{copy.name}.bundle"
    file.unlink(missing_ok=True)
    main = gitio.rev(clone, "main")
    git(copy, "bundle", "create", "-q", str(file), "HEAD", f"^{main}")
    return gitio.fetch_bundle(clone, file, base=main)


def test_a_bundle_holding_only_what_is_new_is_fetched_and_no_branch_is_moved(clone, tmp_path):
    copy = work(clone, tmp_path)
    before = gitio.rev(clone, "main")
    (copy / "a.txt").write_text("a")
    git(copy, "add", "a.txt")
    git(copy, "commit", "-q", "-m", "a")
    git(copy, "bundle", "create", "-q", str(tmp_path / "w.bundle"), "HEAD", f"^{before}")
    after = gitio.fetch_bundle(clone, tmp_path / "w.bundle", base=before)
    assert after == git(copy, "rev-parse", "HEAD") != before
    assert gitio.rev(clone, "main") == before


def bundled(clone, tmp_path):
    """A good bundle of one new commit, as bytes, with the commit."""
    copy = work(clone, tmp_path, "good")
    (copy / "a.txt").write_text("a")
    git(copy, "add", "a.txt")
    git(copy, "commit", "-q", "-m", "a")
    git(copy, "bundle", "create", "-q", str(tmp_path / "good.bundle"), "HEAD", f"^{gitio.rev(clone, 'main')}")
    return (tmp_path / "good.bundle").read_bytes(), git(copy, "rev-parse", "HEAD")


@pytest.mark.parametrize("damage, reason", [
    (lambda data, tip: b"", "the worker's bundle is not a git bundle"),
    (lambda data, tip: b"PK\x03\x04 not a bundle at all", "the worker's bundle is not a git bundle"),
    (lambda data, tip: data.replace(b"# v2", b"# v3", 1), "the worker's bundle is not a git bundle"),
    (lambda data, tip: data[:data.index(b"\n\n")], "the worker's bundle has no end to its header"),
    (lambda data, tip: data[:len(data) - 40], "git could not take the commits in the worker's bundle"),
    (lambda data, tip: data[:data.index(b"PACK") + 20], "git could not take the commits in the worker's bundle"),
    (lambda data, tip: data.replace(b" HEAD\n", b" refs/heads/main\n", 1), "the worker's bundle names something other than HEAD"),
    (lambda data, tip: data.replace(b" HEAD\n", f" HEAD\n{tip} refs/heads/x\n".encode(), 1),
     "the worker's bundle names something other than HEAD"),
])
def test_a_file_that_is_not_a_whole_bundle_of_one_head_is_refused_with_its_reason(clone, tmp_path, damage, reason):
    data, tip = bundled(clone, tmp_path)
    (tmp_path / "w.bundle").write_bytes(damage(data, tip))
    reasons: list[str] = []
    assert gitio.fetch_bundle(clone, tmp_path / "w.bundle", base=gitio.rev(clone, "main"), on_refused=reasons.append) is None
    assert reasons == [reason]
    assert not _has(clone, tip)


@pytest.mark.parametrize("name", ["--upload-pack=touch {marker}", "-c core.fsmonitor=touch {marker}",
                                  "HEAD --upload-pack=touch {marker}"])
def test_a_ref_name_in_a_bundle_that_tries_to_be_an_option_is_refused_and_nothing_runs(clone, tmp_path, name):
    data, tip = bundled(clone, tmp_path)
    marker = tmp_path / "ran"
    (tmp_path / "w.bundle").write_bytes(data.replace(b" HEAD\n", f" {name.format(marker=marker)}\n".encode(), 1))
    reasons: list[str] = []
    assert gitio.fetch_bundle(clone, tmp_path / "w.bundle", base=gitio.rev(clone, "main"), on_refused=reasons.append) is None
    assert reasons == ["the worker's bundle names something other than HEAD"] and not marker.exists()


def test_a_bundle_built_on_a_commit_the_clone_does_not_have_is_refused(clone, tmp_path, victim):
    # A worker that rewrote its history beyond reach of the host's branch.
    git(victim, "commit", "-q", "--allow-empty", "-m", "more")
    git(victim, "bundle", "create", "-q", str(tmp_path / "w.bundle"), "HEAD", "^HEAD~1")
    reasons: list[str] = []
    assert gitio.fetch_bundle(clone, tmp_path / "w.bundle", base=gitio.rev(clone, "main"), on_refused=reasons.append) is None
    assert reasons == ["the worker's bundle builds on commits that are not on its branch"]


def other_branch(clone, tmp_path):
    """A commit on another branch of the clone, built on main: another run's work, which the worker never had."""
    other = work(clone, tmp_path, "other")
    (other / "theirs.txt").write_text("another run's answer\n")
    committed(other, "theirs")
    tip = take(clone, other)
    gitio.set_branch(clone, "ticket/T-002-1", tip)
    gitio.forget_fetch(clone)
    return tip


def test_an_empty_bundle_naming_a_commit_the_clone_already_has_is_refused(clone, tmp_path):
    theirs = other_branch(clone, tmp_path)
    # The header form a worker's bundle has, naming the other branch's commit, with a pack that holds nothing.
    empty = b"PACK\0\0\0\2\0\0\0\0"
    forged = b"# v2 git bundle\n" + f"{theirs} HEAD\n\n".encode() + empty + hashlib.sha1(empty).digest()
    (tmp_path / "w.bundle").write_bytes(forged)
    reasons: list[str] = []
    assert gitio.fetch_bundle(clone, tmp_path / "w.bundle", base=gitio.rev(clone, "main"), on_refused=reasons.append) is None
    assert reasons == ["the worker's bundle names a commit it did not bring"]


def test_a_new_commit_built_on_another_branch_s_commit_is_refused(clone, tmp_path):
    theirs = other_branch(clone, tmp_path)
    # A worker that knew the id: its own commit on top of the other branch, leaving that branch's commit out.
    copy = work(clone, tmp_path, "mine")
    git(copy, "fetch", "-q", str(clone), "ticket/T-002-1")
    git(copy, "checkout", "-q", "FETCH_HEAD")
    (copy / "mine.txt").write_text("x\n")
    committed(copy, "mine")
    git(copy, "bundle", "create", "-q", str(tmp_path / "w.bundle"), "HEAD", f"^{theirs}")
    reasons: list[str] = []
    assert gitio.fetch_bundle(clone, tmp_path / "w.bundle", base=gitio.rev(clone, "main"), on_refused=reasons.append) is None
    assert reasons == ["the worker's bundle builds on commits that are not on its branch"]


def test_a_bundle_whose_object_is_malformed_is_refused_by_the_check_on_the_way_in(clone, tmp_path):
    copy = work(clone, tmp_path)
    tree = git(copy, "rev-parse", "HEAD^{tree}")
    # A commit git itself would never write: its author has no email.
    text = f"tree {tree}\nparent {gitio.rev(clone, 'main')}\nauthor nobody 0 +0000\ncommitter nobody 0 +0000\n\nx\n"
    bad = subprocess.run(["git", "-C", str(copy), "hash-object", "-t", "commit", "-w", "--literally", "--stdin"],
                         input=text, capture_output=True, text=True, check=True).stdout.strip()
    git(copy, "update-ref", "HEAD", bad)
    git(copy, "bundle", "create", "-q", str(tmp_path / "w.bundle"), "HEAD", f"^{gitio.rev(clone, 'main')}")
    assert gitio.fetch_bundle(clone, tmp_path / "w.bundle", base=gitio.rev(clone, "main")) is None
    assert not _has(clone, bad)


def test_forgetting_a_fetch_leaves_no_name_for_its_commits(clone, tmp_path):
    data, tip = bundled(clone, tmp_path)
    assert gitio.fetch_bundle(clone, tmp_path / "good.bundle", base=gitio.rev(clone, "main")) == tip
    gitio.forget_fetch(clone)
    assert not (clone / "FETCH_HEAD").exists()
    gitio.forget_fetch(clone)


def test_a_git_command_that_runs_past_its_limit_is_an_error(tmp_path):
    with pytest.raises(gitio.GitError, match="timed out"):
        gitio.git("-c", "alias.slow=!sleep 5", "slow", cwd=tmp_path, timeout=0.2)


def test_a_bundle_is_one_file_that_clones_to_the_commit_on_the_named_branch(clone, tmp_path):
    tip = gitio.rev(clone, "main")
    gitio.bundle(clone, tip, "airlock-build", tmp_path / "c.bundle")
    assert (tmp_path / "c.bundle").is_file() and gitio.rev(clone, "airlock-build") == tip
    git(tmp_path, "clone", "-q", "-b", "airlock-build", str(tmp_path / "c.bundle"), str(tmp_path / "got"))
    assert git(tmp_path / "got", "rev-parse", "HEAD") == tip and (tmp_path / "got" / "spec" / "SPEC.md").is_file()
    assert git(tmp_path / "got", "branch", "--show-current") == "airlock-build"


def test_a_bundle_holds_only_its_own_commits_history(clone, tmp_path):
    # Another run's branch in the host's clone, with a file of its own: it must not travel with this one.
    other = work(clone, tmp_path, "other")
    (other / "earlier.txt").write_text("an earlier run's answer\n")
    git(other, "add", "earlier.txt")
    git(other, "commit", "-q", "-m", "earlier")
    gitio.set_branch(clone, "ticket/T-001-1", take(clone, other))
    earlier = git(other, "rev-parse", "HEAD:earlier.txt")
    gitio.bundle(clone, gitio.rev(clone, "main"), "ticket/T-001-2", tmp_path / "c.bundle")
    git(tmp_path, "clone", "-q", "-b", "ticket/T-001-2", str(tmp_path / "c.bundle"), str(tmp_path / "got"))
    assert earlier not in objects(tmp_path / "got")


def test_a_bundle_of_something_that_is_not_a_commit_is_an_error(clone, tmp_path):
    with pytest.raises(gitio.GitError):
        gitio.bundle(clone, "0" * 40, "airlock-build", tmp_path / "c.bundle")


def committed(copy, message="change"):
    git(copy, "add", "-A")
    git(copy, "commit", "-q", "-m", message)
    return git(copy, "rev-parse", "HEAD")


@pytest.fixture
def with_ci(clone, tmp_path):
    """A base branch, `ci`, that already holds two workflows. Returns its commit."""
    base = work(clone, tmp_path, "base")
    (base / ".github" / "workflows").mkdir(parents=True)
    (base / ".github" / "workflows" / "ci.yml").write_text("on: push\n")
    (base / ".github" / "workflows" / "old name.yml").write_text("on: push\n")
    committed(base, "the owner's own workflows")
    tip = take(clone, base)
    gitio.set_branch(clone, "ci", tip)
    return tip


def taken(clone, copy):
    return take(clone, copy)


def test_work_that_leaves_the_base_branchs_workflows_alone_changes_none(clone, tmp_path, with_ci):
    copy = work(clone, tmp_path, "a", "ci")
    (copy / "thing.py").write_text("x\n")
    (copy / "github-workflows-notes.md").write_text("not a workflow\n")
    tip = taken(clone, copy) if committed(copy) else None
    assert gitio.touched(clone, with_ci, tip) == ["github-workflows-notes.md", "thing.py"]
    assert gitio.changes_workflows(clone, with_ci, tip) is False


@pytest.mark.parametrize("change", ["edit", "delete", "rename", "add"])
def test_any_change_under_the_workflows_folder_is_seen(clone, tmp_path, with_ci, change):
    copy = work(clone, tmp_path, "a", "ci")
    if change == "edit":
        (copy / ".github" / "workflows" / "ci.yml").write_text("on: pull_request\n")
    elif change == "delete":
        git(copy, "rm", "-q", ".github/workflows/old name.yml")
    elif change == "rename":
        (copy / "docs").mkdir()
        git(copy, "mv", ".github/workflows/ci.yml", "docs/ci.yml")
    else:
        (copy / ".github" / "workflows" / "new.yml").write_text("on: push\n")
    committed(copy)
    assert gitio.changes_workflows(clone, with_ci, taken(clone, copy)) is True


def test_a_workflow_path_with_a_space_or_a_newline_in_it_is_read_whole(clone, tmp_path):
    copy = work(clone, tmp_path, "a")
    (copy / ".github" / "workflows").mkdir(parents=True)
    (copy / ".github" / "workflows" / "a b\nc.yml").write_text("on: push\n")
    (copy / "x y.txt").write_text("x\n")
    committed(copy)
    base, tip = gitio.rev(clone, "main"), taken(clone, copy)
    assert gitio.touched(clone, base, tip) == [".github/workflows/a b\nc.yml", "x y.txt"]
    assert gitio.changes_workflows(clone, base, tip) is True


def test_a_change_to_a_local_action_is_seen_and_the_bases_own_actions_are_left_alone(clone, tmp_path):
    base = work(clone, tmp_path, "base")
    (base / ".github" / "actions" / "setup").mkdir(parents=True)
    (base / ".github" / "actions" / "setup" / "action.yml").write_text("runs: {using: composite, steps: []}\n")
    committed(base, "the owner's own action")
    gitio.set_branch(clone, "acts", take(clone, base))
    start = gitio.rev(clone, "acts")
    untouched = work(clone, tmp_path, "a", "acts")
    (untouched / "thing.py").write_text("x\n")
    committed(untouched)
    assert gitio.changes_workflows(clone, start, taken(clone, untouched)) is False
    changed = work(clone, tmp_path, "b", "acts")
    (changed / ".github" / "actions" / "setup" / "action.yml").write_text("runs: {using: node20, main: x.js}\n")
    committed(changed)
    assert gitio.changes_workflows(clone, start, taken(clone, changed)) is True


@pytest.mark.parametrize("where", [".github", ".github/workflows", ".github/actions"])
def test_a_link_where_github_looks_for_workflows_is_seen(clone, tmp_path, where):
    copy = work(clone, tmp_path, "a")
    (copy / "ci" / "workflows").mkdir(parents=True)
    (copy / "ci" / "workflows" / "x.yml").write_text("on: push\n")
    (copy / where).parent.mkdir(parents=True, exist_ok=True)
    (copy / where).symlink_to("../" * where.count("/") + "ci")
    committed(copy)
    assert gitio.changes_workflows(clone, gitio.rev(clone, "main"), taken(clone, copy)) is True


@pytest.mark.parametrize("where", [".github", ".github/workflows", ".github/actions"])
def test_a_submodule_where_github_looks_for_workflows_is_seen(clone, tmp_path, where):
    copy = work(clone, tmp_path, "a")
    elsewhere = gitio.rev(clone, "main")
    git(copy, "update-index", "--add", "--cacheinfo", f"160000,{elsewhere},{where}")
    git(copy, "commit", "-q", "-m", "a submodule")
    assert gitio.changes_workflows(clone, elsewhere, taken(clone, copy)) is True


def test_a_base_whose_github_folder_is_a_link_has_every_commit_refused(clone, tmp_path):
    # The link decides what GitHub runs, wherever it points; it is judged at the tip, touched or not.
    base = work(clone, tmp_path, "base")
    (base / "ci").mkdir()
    (base / "ci" / "notes.txt").write_text("x\n")
    (base / ".github").symlink_to("ci")
    committed(base, "the owner's link")
    gitio.set_branch(clone, "linked", take(clone, base))
    start = gitio.rev(clone, "linked")
    copy = work(clone, tmp_path, "a", "linked")
    (copy / "thing.py").write_text("x\n")
    committed(copy)
    assert gitio.changes_workflows(clone, start, taken(clone, copy)) is True


GITLAB = {"folders": ("templates/",), "files": (".gitlab-ci.yml", "ci/more.yml")}


@pytest.fixture
def with_gitlab_ci(clone, tmp_path):
    """A base branch, `gl`, that holds a GitLab configuration, a file it includes and an included folder."""
    base = work(clone, tmp_path, "base")
    (base / ".gitlab-ci.yml").write_text("include: {local: ci/more.yml}\n")
    (base / "ci").mkdir()
    (base / "ci" / "more.yml").write_text("test: {script: [x]}\n")
    (base / "ci" / "notes.md").write_text("not configuration\n")
    (base / "templates").mkdir()
    (base / "templates" / "a.yml").write_text("a: {script: [x]}\n")
    committed(base, "the owner's configuration")
    tip = take(clone, base)
    gitio.set_branch(clone, "gl", tip)
    return tip


def gitlab_changed(clone, copy, base, **rule) -> bool:
    committed(copy)
    return gitio.changes_ci(clone, base, taken(clone, copy), **{**GITLAB, **rule})


def test_work_that_leaves_the_gitlab_configuration_alone_changes_none(clone, tmp_path, with_gitlab_ci):
    copy = work(clone, tmp_path, "a", "gl")
    (copy / "thing.py").write_text("x\n")
    (copy / "ci" / "notes.md").write_text("still not configuration\n")
    (copy / "templates.md").write_text("beside the folder, not in it\n")
    assert gitlab_changed(clone, copy, with_gitlab_ci) is False


@pytest.mark.parametrize("change", ["edit", "delete", "rename", "add", "edit included", "add under the folder",
                                    "edit under the folder"])
def test_any_change_to_a_guarded_file_or_under_a_guarded_folder_is_seen(clone, tmp_path, with_gitlab_ci, change):
    copy = work(clone, tmp_path, "a", "gl")
    if change == "edit":
        (copy / ".gitlab-ci.yml").write_text("test: {script: [y]}\n")
    elif change == "delete":
        git(copy, "rm", "-q", ".gitlab-ci.yml")
    elif change == "rename":
        git(copy, "mv", "ci/more.yml", "ci/less.yml")
    elif change == "add":
        git(copy, "rm", "-q", ".gitlab-ci.yml")
        committed(copy, "gone")
        (copy / ".gitlab-ci.yml").write_text("test: {script: [y]}\n")
    elif change == "edit included":
        (copy / "ci" / "more.yml").write_text("test: {script: [y]}\n")
    elif change == "add under the folder":
        (copy / "templates" / "deep").mkdir()
        (copy / "templates" / "deep" / "b.yml").write_text("b: {script: [x]}\n")
    else:
        (copy / "templates" / "a.yml").write_text("a: {script: [y]}\n")
    assert gitlab_changed(clone, copy, with_gitlab_ci) is True


def test_a_configuration_file_added_where_the_base_had_none_is_seen(clone, tmp_path):
    copy = work(clone, tmp_path, "a")
    (copy / ".gitlab-ci.yml").write_text("test: {script: [x]}\n")
    assert gitlab_changed(clone, copy, gitio.rev(clone, "main"), files=(".gitlab-ci.yml",), folders=()) is True


def test_a_guarded_file_is_matched_whatever_its_case_and_however_its_path_is_written(clone, tmp_path):
    copy = work(clone, tmp_path, "a")
    (copy / ".GitLab-CI.yml").write_text("test: {script: [x]}\n")
    base = gitio.rev(clone, "main")
    assert gitlab_changed(clone, copy, base, files=("./.gitlab-ci.yml",), folders=()) is True
    again = work(clone, tmp_path, "b")
    (again / "ci").mkdir()
    (again / "ci" / "x.yml").write_text("x: {script: [x]}\n")
    assert gitlab_changed(clone, again, base, files=("/ci//x.yml",), folders=()) is True
    other = work(clone, tmp_path, "c")
    (other / "Templates" / "z").mkdir(parents=True)
    (other / "Templates" / "z" / "t.yml").write_text("t: 1\n")
    assert gitlab_changed(clone, other, base, files=(), folders=("./templates//",)) is True


@pytest.mark.parametrize("where, target", [(".gitlab-ci.yml", "elsewhere.yml"), ("ci", "elsewhere"),
                                           ("templates", "elsewhere"), ("ci/more.yml", "../elsewhere.yml")])
def test_a_link_at_a_guarded_file_or_folder_or_above_one_is_seen(clone, tmp_path, where, target):
    copy = work(clone, tmp_path, "a")
    (copy / "elsewhere").mkdir()
    (copy / "elsewhere" / "more.yml").write_text("x: 1\n")
    (copy / "elsewhere.yml").write_text("x: 1\n")
    (copy / where).parent.mkdir(parents=True, exist_ok=True)
    (copy / where).symlink_to(target)
    assert gitlab_changed(clone, copy, gitio.rev(clone, "main")) is True


@pytest.mark.parametrize("where", [".gitlab-ci.yml", "ci", "templates", "CI"])
def test_a_submodule_at_a_guarded_file_or_folder_or_above_one_is_seen(clone, tmp_path, where):
    copy = work(clone, tmp_path, "a")
    elsewhere = gitio.rev(clone, "main")
    git(copy, "update-index", "--add", "--cacheinfo", f"160000,{elsewhere},{where}")
    git(copy, "commit", "-q", "-m", "a submodule")
    assert gitio.changes_ci(clone, elsewhere, taken(clone, copy), **GITLAB) is True


def test_a_link_at_the_base_where_the_configuration_is_looked_for_refuses_every_commit(clone, tmp_path):
    base = work(clone, tmp_path, "base")
    (base / "elsewhere.yml").write_text("x: 1\n")
    (base / ".gitlab-ci.yml").symlink_to("elsewhere.yml")
    committed(base, "the owner's link")
    gitio.set_branch(clone, "linked", take(clone, base))
    copy = work(clone, tmp_path, "a", "linked")
    (copy / "thing.py").write_text("x\n")
    assert gitlab_changed(clone, copy, gitio.rev(clone, "linked")) is True


def test_github_s_rule_is_the_general_rule_with_github_s_folders(clone, tmp_path, with_ci, monkeypatch):
    asked: list = []
    monkeypatch.setattr(gitio, "changes_ci", lambda *args, **kwargs: asked.append((args, kwargs)) or True)
    assert gitio.changes_workflows(clone, "a", "b") is True
    assert asked == [((clone, "a", "b"), {"folders": (".github/workflows/", ".github/actions/"), "files": ()})]


def test_an_empty_folder_in_a_rule_guards_the_whole_repository(clone, tmp_path):
    copy = work(clone, tmp_path, "a")
    (copy / "thing.py").write_text("x\n")
    assert gitlab_changed(clone, copy, gitio.rev(clone, "main"), files=(), folders=("",)) is True


def based_on(clone, tmp_path, branch: str, arrange) -> str:
    """A base branch the owner arranged, and a worker's commit on it that changes nothing guarded. Returns the
    worker's commit; the base is `branch`."""
    base = work(clone, tmp_path, "base")
    arrange(base)
    committed(base, "the owner's arrangement")
    gitio.set_branch(clone, branch, take(clone, base))
    copy = work(clone, tmp_path, "a", branch)
    (copy / "thing.py").write_text("x\n")
    committed(copy)
    return taken(clone, copy)


def test_a_link_already_at_the_base_two_folders_down_is_seen_though_the_commit_does_not_touch_it(clone, tmp_path):
    def arrange(base):
        (base / "elsewhere").mkdir()
        (base / "elsewhere" / "x.yml").write_text("x: 1\n")
        (base / "ci" / "deep").mkdir(parents=True)
        (base / "ci" / "deep" / "notes.md").write_text("x\n")
        (base / "ci" / "deep" / "inc").symlink_to("../../elsewhere")
    tip = based_on(clone, tmp_path, "deep", arrange)
    assert gitio.touched(clone, gitio.rev(clone, "deep"), tip) == ["thing.py"]
    assert gitio.changes_ci(clone, gitio.rev(clone, "deep"), tip, folders=(), files=("ci/deep/inc/x.yml",)) is True


def test_a_link_already_at_the_base_is_found_whatever_the_case_of_its_name(clone, tmp_path):
    def arrange(base):
        (base / "elsewhere").mkdir()
        (base / "elsewhere" / "a.yml").write_text("x: 1\n")
        (base / "CI").mkdir()
        (base / "CI" / "notes.md").write_text("x\n")
        (base / "CI" / "Templates").symlink_to("../elsewhere")
    tip = based_on(clone, tmp_path, "cased", arrange)
    assert gitio.changes_ci(clone, gitio.rev(clone, "cased"), tip, folders=("ci/templates/",), files=()) is True


def test_a_submodule_already_at_the_base_is_seen_though_the_commit_does_not_touch_it(clone, tmp_path):
    elsewhere = gitio.rev(clone, "main")

    def arrange(base):
        (base / "ci").mkdir()   # an empty folder at a submodule's place: git keeps the entry
        git(base, "update-index", "--add", "--cacheinfo", f"160000,{elsewhere},ci")
    tip = based_on(clone, tmp_path, "sub", arrange)
    assert gitio.changes_ci(clone, gitio.rev(clone, "sub"), tip, folders=(), files=("ci/x.yml",)) is True


def test_a_rule_path_in_upper_case_guards_the_same_path_in_lower_case(clone, tmp_path):
    copy = work(clone, tmp_path, "a")
    (copy / "ci").mkdir()
    (copy / "ci" / "more.yml").write_text("x: 1\n")
    assert gitlab_changed(clone, copy, gitio.rev(clone, "main"), files=("CI/More.yml",), folders=()) is True


def test_a_file_put_where_a_folder_above_a_guarded_file_would_be_is_seen(clone, tmp_path):
    copy = work(clone, tmp_path, "a")
    (copy / "ci").write_text("not a folder\n")
    assert gitlab_changed(clone, copy, gitio.rev(clone, "main"), files=("ci/more.yml",), folders=()) is True


def test_a_guarded_file_is_not_a_folder_prefix_for_names_that_only_begin_like_it(clone, tmp_path):
    copy = work(clone, tmp_path, "a")
    (copy / "a.ymlx").write_text("x\n")
    (copy / "a.yml").mkdir()   # a folder by the file's name: GitLab reads no file there
    (copy / "a.yml" / "x").write_text("x\n")
    assert gitlab_changed(clone, copy, gitio.rev(clone, "main"), files=("a.yml",), folders=()) is False


def delta_bomb(path: Path, *, base_mb: int = 1, copies: int = 1024) -> None:
    """A bundle of a few kilobytes that asks git for base_mb * copies MiB: one blob of base_mb MiB of zeros, and
    one delta that copies it `copies` times. HEAD names a commit that is nowhere, so it could never be taken; git
    must build the delta's result before it finds that out. The reviewer's bomb, made here."""
    import hashlib
    import struct
    import zlib

    def header(kind: int, size: int) -> bytes:
        out = bytearray([(kind << 4) | (size & 0x0F) | (0x80 if size >> 4 else 0)])
        size >>= 4
        while size:
            out.append((size & 0x7F) | (0x80 if size >> 7 else 0))
            size >>= 7
        return bytes(out)

    def varint(n: int) -> bytes:
        out = bytearray()
        while True:
            out.append((n & 0x7F) | (0x80 if n >> 7 else 0))
            n >>= 7
            if not n:
                return bytes(out)

    blob = b"\0" * (base_mb << 20)
    base = hashlib.sha1(b"blob %d\0" % len(blob) + blob).digest()
    copy = bytes([0x80 | 0x40, base_mb << 4])   # copy from offset 0, base_mb MiB (the third size byte)
    delta = varint(len(blob)) + varint(len(blob) * copies) + copy * copies
    pack = b"PACK" + struct.pack(">II", 2, 2)
    pack += header(3, len(blob)) + zlib.compress(blob, 9)
    pack += header(7, len(delta)) + base + zlib.compress(delta, 9)
    pack += hashlib.sha1(pack).digest()
    path.write_bytes(b"# v2 git bundle\n" + b"1" * 40 + b" HEAD\n\n" + pack)


TAKE_AND_MEASURE = """
import resource, sys, time
from pathlib import Path
from airlock_engine import gitio
began = time.monotonic()
reasons = []
taken = gitio.fetch_bundle(Path(sys.argv[1]), Path(sys.argv[2]), base=sys.argv[3], on_refused=reasons.append)
peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
print(taken, peak, round(time.monotonic() - began, 1), reasons[0] if reasons else "", sep="|")
"""


def test_a_bundle_that_asks_for_a_gibibyte_is_refused_at_once_and_git_stays_small(clone, tmp_path):
    bomb = tmp_path / "bomb.bundle"
    delta_bomb(bomb)
    assert bomb.stat().st_size < 4096
    # A fresh process, so that its children's peak (ru_maxrss of RUSAGE_CHILDREN) is git's alone.
    said = subprocess.run([sys.executable, "-c", TAKE_AND_MEASURE, str(clone), str(bomb), gitio.rev(clone, "main")],
                          capture_output=True, text=True, timeout=120)
    taken, peak, seconds, reason = said.stdout.strip().split("|")
    assert taken == "None" and reason == "the worker's bundle asks git for more memory than the host allows"
    assert int(peak) < 200 << 20 and float(seconds) < 20, said.stdout


def test_the_engine_and_the_guard_limit_git_alike():
    from airlock_sandbox import guard
    assert guard.ALLOC_LIMIT == gitio.ALLOC_LIMIT == "600m"
    assert gitio.environment()["GIT_ALLOC_LIMIT"] == gitio.ALLOC_LIMIT


def test_show_gives_a_file_s_text_at_a_commit_and_none_when_it_is_not_there(project):
    clone = project / "origin.git"
    commit = gitio.rev(clone, "main")
    assert gitio.show(clone, commit, "spec/SPEC.md") == "# The thing\n"
    assert gitio.show(clone, commit, "spec/absent.md") is None
    assert gitio.show(clone, commit, "spec") is None          # a folder is not a file
    assert gitio.show(clone, "0" * 40, "spec/SPEC.md") is None


def test_show_gives_none_for_a_link(project):
    seed = project.parent / "seed"
    (seed / "link.txt").symlink_to("spec/SPEC.md")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "a link")
    git(seed, "push", "-q", str(project / "origin.git"), "main")
    clone = project / "origin.git"
    assert gitio.show(clone, gitio.rev(clone, "main"), "link.txt") is None


def test_line_counts_gives_lines_added_and_removed_for_one_path_and_none_for_a_file_that_is_not_text(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    git(work, "config", "user.email", "a@example.invalid")
    git(work, "config", "user.name", "a")
    (work / "deps.lock").write_text("a 1\nb 1\n")
    (work / "blob.bin").write_bytes(b"\0\1\2")
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "one")
    base = git(work, "rev-parse", "HEAD")
    (work / "deps.lock").write_text("a 1\nb 2\nc 1\n")
    (work / "blob.bin").write_bytes(b"\0\1\2\3")
    git(work, "commit", "-q", "-am", "two")
    tip = git(work, "rev-parse", "HEAD")
    assert gitio.line_counts(work, base, tip, "deps.lock") == (2, 1)
    assert gitio.line_counts(work, base, tip, "blob.bin") is None
    assert gitio.line_counts(work, base, tip, "absent") == (0, 0)


def two_commits(tmp_path, change):
    """A repo with a.txt, run.sh, a*, ab and one more commit made by change(work); returns it, base and tip."""
    work = tmp_path / "work"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    git(work, "config", "user.email", "a@example.invalid")
    git(work, "config", "user.name", "a")
    for name in ("a.txt", "run.sh", "a*", "ab", "same"):
        (work / name).write_text("one\n")
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "one")
    base = git(work, "rev-parse", "HEAD")
    change(work)
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "two")
    return work, base, git(work, "rev-parse", "HEAD")


def test_changed_is_true_for_a_modified_a_deleted_a_mode_changed_and_a_link_replaced_file(tmp_path):
    def change(work):
        (work / "a.txt").write_text("two\n")
        (work / "ab").unlink()
        (work / "run.sh").chmod(0o755)
        (work / "a*").unlink()
        (work / "a*").symlink_to("same")
    work, base, tip = two_commits(tmp_path, change)
    for path in ("a.txt", "ab", "run.sh", "a*"):
        assert gitio.changed(work, base, tip, path) is True, path
    assert gitio.changed(work, base, tip, "same") is False


def test_changed_takes_a_path_literally_so_a_star_matches_only_the_file_so_named(tmp_path):
    work, base, tip = two_commits(tmp_path, lambda work: (work / "ab").write_text("two\n"))
    assert gitio.changed(work, base, tip, "a*") is False
    assert gitio.changed(work, base, tip, "ab") is True


def test_line_counts_refuses_nothing_for_a_digit_that_is_not_ascii_and_takes_a_star_literally(tmp_path):
    work, base, tip = two_commits(tmp_path, lambda work: (work / "ab").write_text("one\ntwo\n"))
    assert gitio.line_counts(work, base, tip, "a*") == (0, 0)
    assert gitio.line_counts(work, base, tip, "ab") == (1, 0)


def sized(tmp_path, change, setup=None):
    """A repo with a.txt (three lines) and blob.bin, one more commit made by change(work); returns it, base and tip."""
    work = tmp_path / "sized"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    git(work, "config", "user.email", "a@example.invalid")
    git(work, "config", "user.name", "a")
    (work / "a.txt").write_text("one\ntwo\nthree\n")
    (work / "blob.bin").write_bytes(b"\0\1\2")
    if setup is not None:
        setup(work)
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "one")
    base = git(work, "rev-parse", "HEAD")
    change(work)
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "two")
    return work, base, git(work, "rev-parse", "HEAD")


def test_change_size_counts_lines_added_and_removed_and_files_changed(tmp_path):
    def change(work):
        (work / "a.txt").write_text("one\n2\nthree\nfour\n")
        (work / "new.txt").write_text("x\ny\n")
    work, base, tip = sized(tmp_path, change)
    assert gitio.change_size(work, base, tip) == gitio.Size(added=4, removed=1, files=2, binary=0)
    assert gitio.change_size(work, base, base) == gitio.Size(added=0, removed=0, files=0, binary=0)


def test_a_binary_file_counts_as_a_changed_file_with_no_lines(tmp_path):
    def change(work):
        (work / "blob.bin").write_bytes(b"\0\1\2\3")
        (work / "a.txt").write_text("one\n")
    work, base, tip = sized(tmp_path, change)
    assert gitio.change_size(work, base, tip) == gitio.Size(added=0, removed=2, files=2, binary=1)


def test_a_path_with_a_tab_or_newline_is_counted_as_one_file(tmp_path):
    def change(work):
        (work / "tab\there").write_text("1\n")
        (work / "line\nbreak").write_text("1\n2\n")
    work, base, tip = sized(tmp_path, change)
    assert gitio.change_size(work, base, tip) == gitio.Size(added=3, removed=0, files=2, binary=0)


def test_a_diff_that_git_cannot_make_gives_none(tmp_path):
    work, base, tip = sized(tmp_path, lambda work: (work / "a.txt").write_text("one\n"))
    assert gitio.change_size(work, base, "0" * 40) is None
    assert gitio.change_size(tmp_path / "nowhere", base, tip) is None


def test_a_diff_that_runs_past_its_time_limit_gives_none(tmp_path, monkeypatch):
    work, base, tip = sized(tmp_path, lambda work: (work / "a.txt").write_text("one\n"))

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], gitio.LIMIT)
    monkeypatch.setattr(gitio.subprocess, "run", slow)
    assert gitio.change_size(work, base, tip) is None


def test_attributes_in_the_worker_s_commit_neither_hide_its_lines_nor_run_a_driver(tmp_path):
    """The host's clone is bare: a .gitattributes the commit adds cannot mark its files binary, and a driver or
    textconv it names does not run, even one the host's clone happened to configure."""
    ran = tmp_path / "ran"
    script = tmp_path / "driver.sh"
    script.write_text(f"#!/bin/sh\ntouch {ran}\ncat \"$1\" 2>/dev/null\n")
    script.chmod(0o755)

    def change(work):
        (work / ".gitattributes").write_text("* -diff\n*.txt diff=evil\n")
        (work / "a.txt").write_text("changed\n")
    work, base, tip = sized(tmp_path, change)
    bare = tmp_path / "bare.git"
    git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    for key in ("diff.evil.command", "diff.evil.textconv", "diff.external"):
        git(bare, "config", key, str(script))
    assert gitio.change_size(bare, base, tip) == gitio.Size(added=3, removed=3, files=2, binary=0)
    assert not ran.exists()



def items(found) -> list[tuple]:
    """What added_text gives, as (path, None, path) for each added file and (path, line, text) for each line."""
    out: list[tuple] = []
    for each in found:
        if each.new:
            out.append((each.path, None, each.path))
        out += [(each.path, number, text) for number, text in zip(each.numbers, each.text.split("\n")) if each.numbers]
    return out


def test_added_lines_and_added_paths_are_read_with_their_places(tmp_path):
    def change(work):
        (work / "a.txt").write_text("one\nnew line\nthree\n")
        (work / "dir").mkdir()
        (work / "dir" / "new file.txt").write_text("a\nb\n")
    work, base, tip = sized(tmp_path, change)
    found = items(gitio.added_text(work, base, tip))
    assert ("dir/new file.txt", None, "dir/new file.txt") in found
    assert ("a.txt", 2, "new line") in found and ("dir/new file.txt", 2, "b") in found
    assert not any(text == "two" for _, _, text in found)   # a removed line is not added
    assert not any(path == "a.txt" and line is None for path, line, _ in found)   # nor is a changed file's path


def test_the_diff_read_runs_no_diff_driver_or_textconv_from_the_commit(tmp_path):
    ran = tmp_path / "ran"
    script = tmp_path / "driver.sh"
    script.write_text(f"#!/bin/sh\ntouch {ran}\ncat \"$1\" 2>/dev/null\n")
    script.chmod(0o755)

    def change(work):
        (work / ".gitattributes").write_text("* -diff\n*.txt diff=evil\n")
        (work / "a.txt").write_text("changed\n")
    work, base, tip = sized(tmp_path, change)
    bare = tmp_path / "bare.git"
    git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    for key in ("diff.evil.command", "diff.evil.textconv", "diff.external"):
        git(bare, "config", key, str(script))
    assert ("a.txt", 1, "changed") in items(gitio.added_text(bare, base, tip))
    assert not ran.exists()


def test_a_diff_that_cannot_be_read_gives_none(tmp_path):
    work, base, tip = sized(tmp_path, lambda work: (work / "a.txt").write_text("one\n"))
    assert gitio.added_text(work, base, "0" * 40) is None


def test_a_diff_over_its_byte_cap_gives_none(tmp_path, monkeypatch):
    monkeypatch.setattr(gitio, "MAX_ADDED_BYTES", 10)
    work, base, tip = sized(tmp_path, lambda work: (work / "a.txt").write_text("x" * 100 + "\n"))
    assert gitio.added_text(work, base, tip) is None


def test_the_messages_of_the_new_commits_are_read(tmp_path):
    work, base, tip = sized(tmp_path, lambda work: (work / "a.txt").write_text("one\n"))
    assert gitio.messages(work, base, tip) == ["two\n"]
    assert gitio.messages(work, base, "0" * 40) is None


def test_a_file_turned_into_a_link_is_read_and_not_taken_for_an_unreadable_diff(tmp_path):
    def change(work):
        (work / "a.txt").unlink()
        (work / "a.txt").symlink_to("blob.bin")
        (work / "b.txt").write_text("airlock\n")
    work, base, tip = sized(tmp_path, change)
    found = gitio.added_text(work, base, tip)
    assert found is not None
    assert any(each.path == "b.txt" and "airlock" in each.text for each in found)


def test_the_messages_are_read_without_asking_gpg_about_signatures(tmp_path, monkeypatch):
    work, base, tip = sized(tmp_path, lambda work: (work / "a.txt").write_text("one\n"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "log.showSignature")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    assert gitio.messages(work, base, tip) == ["two\n"]
