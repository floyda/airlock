"""The real toy tests leave the toy repository as they found it: no branch of their ticket before they start, and
after, whatever the outcome, no pull request (or merge request) opened left open and no branch pushed left behind.
Through `gh` on GitHub, and `glab api` on gitlab.com."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import urllib.parse
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

Gh = Callable[..., str]   # runs gh (or glab) with these arguments and returns what it printed; raises when it fails
TOY = Path(__file__).resolve().parents[2] / "examples" / "toy"
GITLAB = "gitlab.com"


def gh(*args: str) -> str:
    """gh, with the host's own login."""
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
                          timeout=120).stdout


def glab(*args: str) -> str:
    """glab, with the host's own login, and without its switch for printing requests."""
    env = {key: value for key, value in os.environ.items() if key != "GLAB_DEBUG_HTTP"}
    return subprocess.run(["glab", *args], capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
                          env=env, timeout=120).stdout


def _quoted(text: str) -> str:
    return urllib.parse.quote(text, safe="")


def _lab(run: Gh, method: str, where: str, body: dict | None = None) -> str:
    """One `glab api` call on gitlab.com; a body goes as a JSON file, as the engine sends one."""
    if body is None:
        return run("api", "--hostname", GITLAB, "-X", method, where)
    with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
        json.dump(body, file)
        file.flush()
        return run("api", "--hostname", GITLAB, "-X", method, where, "--input", file.name,
                   "-H", "Content-Type: application/json")


def branches(repo: str, prefix: str, run: Gh | None = None, *, forge: str = "github") -> list[str]:
    """The repository's branches whose names begin with prefix."""
    if forge == "gitlab":
        listed = json.loads(_lab(run or glab, "GET", f"projects/{_quoted(repo)}/repository/branches"
                                                        f"?search={_quoted('^' + prefix)}&per_page=100") or "[]")
        return [each["name"] for each in listed if each["name"].startswith(prefix)]
    listed = json.loads((run or gh)("api", f"repos/{repo}/git/matching-refs/heads/{prefix}") or "[]")
    return [each["ref"].removeprefix("refs/heads/") for each in listed]


def refuse_if_left(repo: str, ticket: str, run: Gh | None = None, *, forge: str = "github") -> None:
    """Fail before anything starts if an earlier run left a branch of the ticket: the run would push onto it."""
    if left := branches(repo, f"ticket/{ticket}-", run, forge=forge):
        pytest.fail(f"{repo} already has the branch {', '.join(left)}, left by an earlier run; close its pull request "
                    f"and delete the branch, then run the test again", pytrace=False)


@dataclass
class Started:
    """The run the test started, once control names it: its branch is the one to remove. Given as `on_run`."""
    run_id: str | None = None

    def __call__(self, run_id: str) -> None:
        self.run_id = run_id


def remove(repo: str, branch: str, run: Gh | None = None, *, forge: str = "github") -> None:
    """Close the branch's open pull (or merge) requests, then delete the branch. Either may already be gone."""
    if forge == "gitlab":
        run = run or glab
        project = f"projects/{_quoted(repo)}"
        opened = _lab(run, "GET", f"{project}/merge_requests?state=opened&source_branch={_quoted(branch)}")
        for each in json.loads(opened or "[]"):
            _lab(run, "PUT", f"{project}/merge_requests/{int(each['iid'])}", {"state_event": "close"})
        if branch in branches(repo, branch, run, forge=forge):   # the prefix also finds ticket/T-001-10
            _lab(run, "DELETE", f"{project}/repository/branches/{_quoted(branch)}")
        return
    run = run or gh
    for each in json.loads(run("pr", "list", "--repo", repo, "--head", branch, "--state", "open", "--json", "number")):
        run("pr", "close", str(each["number"]), "--repo", repo)
    if branch in branches(repo, branch, run):   # the prefix also finds ticket/T-001-10 for ticket/T-001-1
        run("api", "-X", "DELETE", f"repos/{repo}/git/refs/heads/{branch}")


def gitlab_lanes(project: str, folder: Path) -> Path:
    """The GitLab example lane file, written into folder for this project, with the toy's own spec, hidden tests and
    tickets: the project's path is not committed, so the example holds OWNER/airlock-toy."""
    text = (TOY / "lanes-gitlab.yaml").read_text().replace("OWNER/airlock-toy", project)
    for setting in ("spec", "holdouts", "tickets"):
        text = text.replace(f"    {setting}:".ljust(16) + setting, f"    {setting}:".ljust(16) + str(TOY / setting))
    written = folder / "lanes.yaml"
    written.write_text(text)
    return written


@contextmanager
def cleaned_up(repo: str, run: Gh | None = None, *, forge: str = "github") -> Iterator[Started]:
    """Remove the started run's branch and pull request when the block ends, however it ends. A clean-up that fails
    after the block failed is a note on the block's own failure, not in its place."""
    started = Started()
    try:
        yield started
    except BaseException as failed:
        if started.run_id is not None:
            try:
                remove(repo, f"ticket/{started.run_id}", run, forge=forge)
            except Exception as also:
                failed.add_note(f"and cleaning up ticket/{started.run_id} on {repo} failed too: {also!r}")
        raise
    if started.run_id is not None:
        remove(repo, f"ticket/{started.run_id}", run, forge=forge)
