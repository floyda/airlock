import pytest

from airlock_engine import gitio
from engine_helpers import git


@pytest.fixture
def clone(project, tmp_path):
    dest = tmp_path / "clone.git"
    gitio.git("clone", "--quiet", "--bare", str(project / "origin.git"), str(dest))
    return dest


def work(clone, tmp_path, name="work"):
    gitio.checkout(clone, "main", tmp_path / name, "airlock worker", "worker@example.invalid")
    return tmp_path / name


def test_a_failing_git_command_is_an_error_with_its_last_words(tmp_path):
    with pytest.raises(gitio.GitError, match="rev-parse failed"):
        gitio.git("rev-parse", "HEAD", cwd=tmp_path)


def test_a_checkout_has_the_identity_set_and_no_remote(clone, tmp_path):
    copy = work(clone, tmp_path)
    assert git(copy, "config", "user.email") == "worker@example.invalid" and git(copy, "config", "user.name") == "airlock worker"
    assert git(copy, "remote") == "" and git(copy, "branch", "--show-current") == "main"
    assert (copy / "spec" / "SPEC.md").is_file()


def test_a_tree_or_one_folder_of_it_is_exported_without_git(clone, tmp_path):
    base = gitio.rev(clone, "main")
    gitio.export(clone, base, "", tmp_path / "all")
    gitio.export(clone, base, "spec", tmp_path / "spec")
    assert sorted(p.name for p in (tmp_path / "all").iterdir()) == ["build.sh", "spec"]
    assert [p.name for p in (tmp_path / "spec").iterdir()] == ["SPEC.md"]
    with pytest.raises(gitio.GitError):
        gitio.export(clone, base, "nowhere", tmp_path / "none")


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
