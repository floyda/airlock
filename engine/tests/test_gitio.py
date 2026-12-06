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
    commit = gitio.fetch_head(clone, copy)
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
    after = gitio.fetch_head(clone, copy)
    assert after == git(copy, "rev-parse", "HEAD") != before
    assert gitio.rev(clone, "main") == before
    assert gitio.is_ancestor(clone, before, after) and not gitio.is_ancestor(clone, after, before)
    gitio.set_branch(clone, "ticket/T-001-1", after)
    assert gitio.rev(clone, "ticket/T-001-1") == after


def test_a_folder_with_no_commit_or_no_repo_gives_nothing(clone, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert gitio.fetch_head(clone, empty) is None
    git(empty, "init", "-q")
    assert gitio.fetch_head(clone, empty) is None


def test_a_copied_out_repo_that_borrows_objects_from_elsewhere_is_refused(clone, tmp_path):
    copy = work(clone, tmp_path)
    (copy / ".git" / "objects" / "info").mkdir(exist_ok=True)
    (copy / ".git" / "objects" / "info" / "alternates").write_text(str(clone / "objects") + "\n")
    assert gitio.fetch_head(clone, copy) is None
    other = work(clone, tmp_path, "other")
    pointer = tmp_path / "pointer"
    pointer.mkdir()
    (pointer / ".git").write_text(f"gitdir: {other / '.git'}\n")
    assert gitio.fetch_head(clone, pointer) is None


def test_a_hook_in_the_copied_out_repo_is_never_run(clone, tmp_path):
    copy = work(clone, tmp_path)
    for name in ("pre-push", "post-checkout", "reference-transaction", "pre-auto-gc"):
        hook = copy / ".git" / "hooks" / name
        hook.write_text(f"#!/bin/sh\ntouch {tmp_path / 'ran'}\n")
        hook.chmod(0o755)
    (copy / "a.txt").write_text("a")
    git(copy, "add", "a.txt")
    git(copy, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "a")
    assert gitio.fetch_head(clone, copy) is not None
    assert not (tmp_path / "ran").exists()


def test_a_copied_out_repo_with_settings_a_checkout_does_not_have_is_refused(clone, tmp_path):
    copy = work(clone, tmp_path)
    git(copy, "config", "core.fsmonitor", "touch " + str(tmp_path / "ran"))
    assert gitio.fetch_head(clone, copy) is None
    git(copy, "config", "--unset", "core.fsmonitor")
    git(copy, "config", "include.path", "/etc/hosts")
    assert gitio.fetch_head(clone, copy) is None
    assert not (tmp_path / "ran").exists()


def test_a_copied_out_repo_with_a_link_inside_its_git_folder_is_refused(clone, tmp_path):
    copy = work(clone, tmp_path)
    (copy / ".git" / "objects" / "info").mkdir(exist_ok=True)
    (copy / ".git" / "objects" / "info" / "link").symlink_to(tmp_path)
    assert gitio.fetch_head(clone, copy) is None
    linked = work(clone, tmp_path, "linked")
    moved = tmp_path / "moved"
    (linked / ".git").rename(moved)
    (linked / ".git").symlink_to(moved)
    assert gitio.fetch_head(clone, linked) is None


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
    import subprocess
    return subprocess.run(["git", "cat-file", "-e", commit], cwd=clone, capture_output=True).returncode == 0


def test_a_decoy_git_folder_with_a_repo_at_the_root_that_names_another_is_refused(clone, victim, tmp_path):
    secret = git(victim, "rev-parse", "HEAD")
    decoy = tmp_path / "decoy"
    (decoy / ".git").mkdir(parents=True)
    (decoy / ".git" / "config").write_text("")
    (decoy / "HEAD").write_text("ref: refs/heads/main\n")
    (decoy / "refs" / "heads").mkdir(parents=True)
    (decoy / "refs" / "heads" / "main").write_text(secret + "\n")
    (decoy / "objects").mkdir()
    (decoy / "commondir").write_text(str(victim / ".git") + "\n")
    assert gitio.fetch_head(clone, decoy) is None
    assert not _has(clone, secret)


def test_an_empty_git_folder_with_a_root_level_repo_borrowing_objects_is_refused(clone, victim, tmp_path):
    secret = git(victim, "rev-parse", "HEAD")
    decoy = tmp_path / "decoy"
    (decoy / ".git").mkdir(parents=True)
    (decoy / "HEAD").write_text("ref: refs/heads/main\n")
    (decoy / "refs" / "heads").mkdir(parents=True)
    (decoy / "refs" / "heads" / "main").write_text(secret + "\n")
    (decoy / "objects" / "info").mkdir(parents=True)
    (decoy / "objects" / "info" / "alternates").write_text(str(victim / ".git" / "objects") + "\n")
    assert gitio.fetch_head(clone, decoy) is None
    assert not _has(clone, secret)


def test_a_git_file_inside_the_git_folder_pointing_elsewhere_is_not_followed(clone, victim, tmp_path):
    secret = git(victim, "rev-parse", "HEAD")
    decoy = tmp_path / "decoy"
    (decoy / ".git").mkdir(parents=True)
    (decoy / ".git" / ".git").write_text(f"gitdir: {victim / '.git'}\n")
    assert gitio.fetch_head(clone, decoy) is None
    assert not _has(clone, secret)


def test_a_head_naming_something_that_is_not_a_commit_gives_nothing(clone, tmp_path):
    copy = work(clone, tmp_path)
    tree = git(copy, "rev-parse", "HEAD^{tree}")
    (copy / ".git" / "HEAD").write_text(tree + "\n")
    assert gitio.fetch_head(clone, copy) is None


def test_a_refusal_says_why_and_an_empty_repo_does_not(clone, tmp_path):
    reasons = []
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q")
    assert gitio.fetch_head(clone, empty, on_refused=reasons.append) is None and reasons == []
    copy = work(clone, tmp_path)
    git(copy, "config", "core.autocrlf", "input")
    assert gitio.fetch_head(clone, copy, on_refused=reasons.append) is None
    assert len(reasons) == 1 and "core.autocrlf" in reasons[0] and "\n" not in reasons[0]


def test_only_the_settings_a_clone_writes_are_allowed_for_remotes_and_branches(clone, tmp_path):
    copy = work(clone, tmp_path)
    git(copy, "config", "remote.origin.url", "elsewhere")
    git(copy, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    git(copy, "config", "branch.main.remote", "origin")
    git(copy, "config", "branch.main.merge", "refs/heads/main")
    assert gitio.fetch_head(clone, copy) is not None
    git(copy, "config", "remote.origin.promisor", "true")
    assert gitio.fetch_head(clone, copy) is None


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
    gitio.set_branch(clone, "ticket/T-001-1", gitio.fetch_head(clone, other))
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
    tip = gitio.fetch_head(clone, base)
    gitio.set_branch(clone, "ci", tip)
    return tip


def taken(clone, copy):
    return gitio.fetch_head(clone, copy)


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


def test_a_setting_whose_subsection_has_a_space_is_judged_as_one_key(clone, tmp_path):
    copy = work(clone, tmp_path)
    (copy / "thing.py").write_text("x\n")
    committed(copy)
    with open(copy / ".git" / "config", "a") as config:
        config.write('[branch "a b"]\n\tmerge = refs/heads/main\n\tremote = .\n')
    assert gitio.fetch_head(clone, copy) is not None            # every key ends in a plain branch setting
    with open(copy / ".git" / "config", "a") as config:
        config.write('[branch "x core.fsmonitor"]\n\tpushRemote = y\n')
    reasons: list[str] = []
    assert gitio.fetch_head(clone, copy, on_refused=reasons.append) is None
    assert reasons == ["setting not in a plain repository: branch.x core.fsmonitor.pushremote"]


def test_a_change_to_a_local_action_is_seen_and_the_bases_own_actions_are_left_alone(clone, tmp_path):
    base = work(clone, tmp_path, "base")
    (base / ".github" / "actions" / "setup").mkdir(parents=True)
    (base / ".github" / "actions" / "setup" / "action.yml").write_text("runs: {using: composite, steps: []}\n")
    committed(base, "the owner's own action")
    gitio.set_branch(clone, "acts", gitio.fetch_head(clone, base))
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
    gitio.set_branch(clone, "linked", gitio.fetch_head(clone, base))
    start = gitio.rev(clone, "linked")
    copy = work(clone, tmp_path, "a", "linked")
    (copy / "thing.py").write_text("x\n")
    committed(copy)
    assert gitio.changes_workflows(clone, start, taken(clone, copy)) is True
