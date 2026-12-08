"""The real toy test leaves the toy repository as it found it: no branch of its ticket before it starts, and after it,
whatever its outcome, no pull request it opened left open and no branch it pushed left behind. Through `gh`."""
from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import pytest

Gh = Callable[..., str]   # runs gh with these arguments and returns what it printed; raises when gh fails


def gh(*args: str) -> str:
    """gh, with the host's own login."""
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
                          timeout=120).stdout


def branches(repo: str, prefix: str, run: Gh = gh) -> list[str]:
    """The repository's branches whose names begin with prefix."""
    listed = json.loads(run("api", f"repos/{repo}/git/matching-refs/heads/{prefix}") or "[]")
    return [each["ref"].removeprefix("refs/heads/") for each in listed]


def refuse_if_left(repo: str, ticket: str, run: Gh = gh) -> None:
    """Fail before anything starts if an earlier run left a branch of the ticket: the run would push onto it."""
    if left := branches(repo, f"ticket/{ticket}-", run):
        pytest.fail(f"{repo} already has the branch {', '.join(left)}, left by an earlier run; close its pull request "
                    f"and delete the branch, then run the test again", pytrace=False)


@dataclass
class Started:
    """The run the test started, once control names it: its branch is the one to remove. Given as `on_run`."""
    run_id: str | None = None

    def __call__(self, run_id: str) -> None:
        self.run_id = run_id


def remove(repo: str, branch: str, run: Gh = gh) -> None:
    """Close the branch's open pull requests, then delete the branch. Either may already be gone."""
    for each in json.loads(run("pr", "list", "--repo", repo, "--head", branch, "--state", "open", "--json", "number")):
        run("pr", "close", str(each["number"]), "--repo", repo)
    if branch in branches(repo, branch, run):   # the prefix also finds ticket/T-001-10 for ticket/T-001-1
        run("api", "-X", "DELETE", f"repos/{repo}/git/refs/heads/{branch}")


@contextmanager
def cleaned_up(repo: str, run: Gh = gh) -> Iterator[Started]:
    """Remove the started run's branch and pull request when the block ends, however it ends. A clean-up that fails
    after the block failed is a note on the block's own failure, not in its place."""
    started = Started()
    try:
        yield started
    except BaseException as failed:
        if started.run_id is not None:
            try:
                remove(repo, f"ticket/{started.run_id}", run)
            except Exception as also:
                failed.add_note(f"and cleaning up ticket/{started.run_id} on {repo} failed too: {also!r}")
        raise
    if started.run_id is not None:
        remove(repo, f"ticket/{started.run_id}", run)
