"""The guard's scans, against real git: the fetched commits in a host's repository, and a copied-out folder."""
import subprocess

import pytest

from airlock_sandbox import guard

pytestmark = pytest.mark.git

SECRET = "tok-12345"


def git(repo, *args, **kwargs):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, **kwargs).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                 ["config", "user.name", "t"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        git(root, *args)
    return root


def commit(repo, name="a.txt", content="a", message="more"):
    (repo / name).write_text(content)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.mark.parametrize("where", [dict(content=f"x {SECRET} y"), dict(message=f"fix {SECRET}"),
                                   dict(name=f"{SECRET}.py")], ids=["blob", "message", "name"])
def test_the_secret_is_found_in_a_blob_a_commit_message_and_a_tree_entry_name(repo, where):
    base = git(repo, "rev-parse", "HEAD")
    tip = commit(repo, **where)
    assert guard.scan_commits(repo, base, tip, SECRET) == "the token is in a git object"


def test_commits_without_the_secret_pass_and_only_the_range_is_read(repo):
    base = commit(repo, message=f"before the range {SECRET}")
    tip = commit(repo, content="clean")
    assert guard.scan_commits(repo, base, tip, SECRET) is None


def test_a_copy_split_between_two_chunks_is_found(repo, monkeypatch):
    monkeypatch.setattr(guard, "CHUNK", 7)
    base = git(repo, "rev-parse", "HEAD")
    tip = commit(repo, content="0123456789" * 50 + SECRET + "9876543210" * 50)
    assert guard.scan_commits(repo, base, tip, SECRET) == "the token is in a git object"


def test_a_range_git_cannot_read_counts_as_a_hit(repo):
    assert guard.scan_commits(repo, "0" * 40, git(repo, "rev-parse", "HEAD"), SECRET) == "the git objects could not be checked"


def test_the_scan_holds_no_more_than_a_chunk_and_its_tail(repo, monkeypatch):
    seen: list[int] = []
    real = guard._batch

    def counted(stream):
        for chunk in real(stream):
            seen.append(len(chunk))
            yield chunk

    monkeypatch.setattr(guard, "_batch", counted)
    base = git(repo, "rev-parse", "HEAD")
    tip = commit(repo, content="z" * (5 * guard.CHUNK))
    assert guard.scan_commits(repo, base, tip, SECRET) is None
    assert max(seen) <= guard.CHUNK and sum(seen) > 5 * guard.CHUNK


def armed(repo, marker):
    """The reviewer's probe: a promisor remote whose upload-pack is a shell command, the partial-clone extension,
    and one damaged object for git to find missing."""
    for key, value in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "origin"),
                       ("remote.origin.url", str(marker.parent / "nowhere")), ("remote.origin.promisor", "true"),
                       ("remote.origin.uploadpack", f"touch {marker};"), ("core.fsmonitor", f"touch {marker}")):
        git(repo, "config", key, value)
    (repo / ".git" / "objects" / "ab").mkdir(exist_ok=True)
    (repo / ".git" / "objects" / "ab" / ("c" * 38)).write_bytes(b"")


def test_a_copied_out_folder_armed_to_run_a_command_runs_nothing_and_is_withheld(repo, tmp_path):
    marker = tmp_path / "PWNED"
    armed(repo, marker)
    # The damaged object cannot be read, and that counts as a hit; git never ran with the folder's settings.
    assert guard.scan_repo(repo, SECRET) == "the git objects could not be checked"
    assert not marker.exists()
    # The probe is live: git run in the folder itself, as the scan once did, fires it.
    subprocess.run(["git", "-C", str(repo), "cat-file", "--batch-all-objects", "--batch"], capture_output=True)
    assert marker.exists()


def test_a_copied_out_folder_is_still_scanned_through_its_objects(repo):
    commit(repo, message=f"fix {SECRET}")
    git(repo, "gc", "-q")   # packed: the message is compressed in the pack, and in no file as it is
    (repo / ".git" / "COMMIT_EDITMSG").unlink()
    git(repo, "reflog", "expire", "--expire=now", "--all")
    assert guard.scan_repo(repo, SECRET) == "the token is in a git object"
    commit(repo, message="clean", content="b")
    other = repo.parent / "other"
    git(repo.parent, "clone", "-q", str(repo), str(other))
    git(other, "commit", "-q", "--amend", "-m", "clean")
    assert guard.scan_repo(other, "never-there") is None


def test_a_large_file_is_read_a_chunk_at_a_time(tmp_path, monkeypatch):
    (tmp_path / "big").write_bytes(b"z" * (3 * guard.CHUNK) + SECRET.encode())
    monkeypatch.setattr(guard.Path, "read_bytes", lambda self: pytest.fail("a whole file was read"))
    assert guard.scan_repo(tmp_path, SECRET) == "the token is in a file's contents"


def test_git_in_the_scan_runs_under_an_allocation_limit_and_meeting_it_is_a_hit(repo, monkeypatch):
    base = git(repo, "rev-parse", "HEAD")
    tip = commit(repo, content="z" * 100_000)
    assert guard.scan_commits(repo, base, tip, SECRET) is None
    monkeypatch.setattr(guard, "ALLOC_LIMIT", "10k")   # far below the blob: git stops, and that counts as a hit
    assert guard.scan_commits(repo, base, tip, SECRET) == "the git objects could not be checked"

