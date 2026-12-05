import pytest

from airlock_engine import gitio
from conftest import git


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
