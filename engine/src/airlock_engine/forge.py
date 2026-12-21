"""Where the repo lives: clone it, push a ticket's branch, open its pull request. The host does this, never a sandbox."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import yaml

from . import gitio
from .faults import Fault
from .lanes import HOST, Repo

DELAYS = (30, 120, 300)   # seconds before the first, second and third retry of a call that could not reach the forge
T = TypeVar("T")

PIPELINE_LOOKS = 3   # times a forge is asked for a pipeline already made for a commit: a merge request's comes a moment late
PIPELINE_WAIT = 2    # seconds between two looks
# Why no pipeline was started, in airlock's own words: a line of the pull request's body, where nothing the forge
# said may go.
PIPELINE_WHY = {"unasked": "GitLab could not be asked whether one had run",
                "refused": "GitLab would not start one; pipelines may be off for the project, or nothing in its "
                           "configuration runs for this branch",
                "unread": "GitLab's answer could not be read"}
GITLAB_CI = ".gitlab-ci.yml"   # where GitLab looks for a project's configuration unless its settings say otherwise
INCLUDE_DEPTH = 10             # how deep `include: local:` is followed, file within file
CONFIG_MAX = 1 << 20           # a configuration file larger than this is not parsed
# A `local:` found by a plain search: quoted whole, or bare up to a space or a sign that ends it.
LOCAL_TEXT = re.compile(r"""local['"]?\s*:\s*(?:'([^'\n]+)'|"([^"\n]+)"|([^'"\s,{}\[\]#]+))""")


def github_ci_rule() -> dict:
    """GitHub's: its workflows and the local actions they use."""
    return {"forge": "github", "folders": list(gitio.CI_FOLDERS), "files": []}


# A pipeline's states under pipelines: gate: those it ends in, and GitLab's others, which are all on the way: running,
# or waiting to run (queued).
PIPELINE_ENDS = ("success", "failed", "canceled", "skipped")
ON_THE_WAY = ("queued", "running")   # either forge's state on the way, in airlock's two words
JOB_PAGES = 10   # pages of 100 failed jobs read at most; past that the pipeline is not read
PIPELINE_ON_THE_WAY = ("created", "waiting_for_resource", "preparing", "pending", "running", "manual", "scheduled")


# pipelines: gate on GitHub. A run's status on the way, and its conclusions: those that pass, those that fail, and
# those that neither pass nor fail an attempt. Anything else is an answer that cannot be read.
RUN_ON_THE_WAY = ("queued", "in_progress", "waiting", "requested", "pending")   # in_progress is running; the rest queued
RUN_ENDS = {"success": "success", "neutral": "success", "failure": "failed", "timed_out": "failed",
            "cancelled": "cancelled", "skipped": "skipped", "action_required": "action_required",
            "startup_failure": "startup_failure", "stale": "stale"}
JOB_FAILED = ("failure", "timed_out")
LOG_MAX = 64 * 1024 * 1024   # the most read of any one job's log; a longer log is not kept
REFUSED = re.compile(r"\(HTTP (401|403|429)\)")


@dataclass(frozen=True)
class Job:
    """A failed job of a pipeline: its number, and its name and stage as the project's configuration gives them. On
    GitHub the stage is the job's workflow, and step the name of its first failed step, if GitHub names one."""
    id: int
    name: str
    stage: str
    step: str | None = None


@dataclass(frozen=True)
class Run:
    """A workflow run a push to the ticket's branch started on GitHub: its id and its workflow's name."""
    id: int
    workflow: str


@dataclass(frozen=True)
class Gated:
    """A pipeline the gate started on GitLab: its number, or None when GitLab would not start one, and its kind:
    branch, merge_request or merged_result (the branch merged with the target branch as it is now)."""
    number: int | None
    kind: str


GATE_KINDS = ("branch", "merge_request", "merged_result")


class Unreachable(Exception):
    """One call to the forge did not succeed."""


class TooMany(Unreachable):
    """GitHub answered, with more than airlock reads: neither a pass nor a fail, and not a forge that could not be
    asked."""


class Refused(Exception):
    """The forge answered a push with no: the branch there has moved on, or a rule or hook turned it down. Never
    retried."""


class ForgeError(RuntimeError):
    """The forge answered, but not with what was expected. Not retried."""


class Forge:
    def __init__(self, sleep: Callable[[float], None] = time.sleep, *, timeout: float = gitio.LIMIT) -> None:
        self._sleep = sleep
        self._timeout = timeout  # seconds one git, gh or glab call may run

    # What a kind of forge supplies.
    def _url(self, name: str) -> str: raise NotImplementedError
    def _git_options(self) -> list[str]: return []
    def _login_ok(self) -> bool: return True
    def _host(self) -> str | None: return None   # the forge's host, to see whether it can be reached at all
    def _find(self, name: str, branch: str) -> dict | None: raise NotImplementedError
    def _open(self, name: str, branch: str, base: str, title: str, body: str, draft: bool) -> dict:
        raise NotImplementedError
    def _rewrite(self, name: str, found: dict, title: str, body: str, draft: bool) -> None: raise NotImplementedError
    def push_options(self) -> list[str]: return []   # given to every git push, after its own options

    def pipeline_for(self, name: str, branch: str, commit: str) -> dict | None:
        """Make sure one pipeline has run for a commit that passed: {"url", "started"}, or {"url": None, "why"}. None
        when this forge starts none. Never raises: a pipeline never fails a run."""
        return None

    def pipeline_address(self, name: str, url: object) -> bool:
        """Whether a recorded address is one airlock makes for a pipeline of the project. False on a forge without."""
        return False

    def pull_address(self, name: str, url: object) -> bool:
        """Whether a recorded address is the forge's own for a pull request of the project. False on a forge whose
        pull requests have no web address."""
        return False

    def ci_rule(self, name: str, clone: Path, base_commit: str) -> dict | None:
        """What CI configuration a worker's commit may not change, worked out once from the base commit: folders,
        files, and the kind of forge, which chooses the words a worker is told. GitHub's unless a kind of forge says
        otherwise."""
        return github_ci_rule()

    def read_file(self, name: str, base: str, path: str) -> str | None: raise NotImplementedError
    def pr_state(self, name: str, branch: str) -> str | None: raise NotImplementedError

    def _retry(self, what: str, call: Callable[[], T]) -> T:
        """Make the call; retry only it, not the stage. git cannot tell a rejected login from no network, so ask. With
        no network, the login check fails too: a forge whose host cannot be reached at all has not rejected anything,
        and the call is retried as one that could not reach it."""
        for delay in (*DELAYS, None):
            try:
                return call()
            except Unreachable as exc:
                if self._reachable() and not self._login_ok():
                    raise Fault("login_rejected", f"{what}: the forge rejected the login") from None
                if delay is None:
                    raise Fault("forge_unreachable", f"{what}: {exc}") from None
                self._sleep(delay)
        raise AssertionError("unreachable")

    def _reachable(self) -> bool:
        """Whether the forge's host answers a plain connection now. True for a forge with no host. Never raises."""
        host = self._host()
        if host is None:
            return True
        from . import network
        try:
            return network.reachable(host)
        except Exception:
            return True

    def _limit(self) -> dict:
        # Only a limit that differs from git's own default is passed on.
        return {} if self._timeout == gitio.LIMIT else {"timeout": self._timeout}

    def _git(self, *args: str, cwd: Path | None = None) -> str:
        try:
            return gitio.git(*self._git_options(), *args, cwd=cwd, **self._limit())
        except gitio.GitError as exc:
            raise Unreachable(str(exc)) from None

    def clone(self, name: str, base: str, dest: Path) -> str:
        """A bare clone at dest, replacing whatever was there. Returns the base branch's commit."""
        def call() -> None:
            shutil.rmtree(dest, ignore_errors=True)
            self._git("clone", "--quiet", "--bare", self._url(name), str(dest))

        self._retry("clone", call)
        try:
            return gitio.rev(dest, base)
        except gitio.GitError:
            raise Fault("misconfigured", f"the repo has no branch {base}") from None

    def branch_tip(self, name: str, branch: str) -> str | None:
        """The commit the branch is at on the forge, or None when it has no such branch. Asked once: a command that
        checks before it starts must not wait; Unreachable when it cannot be asked."""
        listed = self._git("ls-remote", self._url(name), f"refs/heads/{branch}")
        for line in listed.splitlines():
            commit, _, ref = line.partition("\t")
            if ref == f"refs/heads/{branch}":
                return commit
        return None

    def push(self, clone: Path, name: str, branch: str) -> None:
        """Push one branch. Never forced: a push that would rewrite the branch is refused by the forge, and a refusal
        is the forge's answer, not a forge that could not be reached: it stops the run at once as push_refused."""
        ref = f"refs/heads/{branch}"

        def call() -> None:
            try:
                gitio.git(*self._git_options(), "push", "--quiet", "--porcelain", *self.push_options(),
                          self._url(name), f"{ref}:{ref}", cwd=clone, **self._limit())
            except gitio.GitError as exc:
                # --porcelain gives each ref's outcome on its own line, flagged "!" when the forge turned it down.
                # Those lines go to standard output, not standard error: they are kept, so the forge's reason is.
                refused = [line.split("\t") for line in exc.stdout.splitlines() if line.startswith("!\t")]
                if refused:
                    said = "; ".join(f"{parts[1] if len(parts) > 1 else '?'} {parts[2] if len(parts) > 2 else ''}"
                                     .strip() for parts in refused)
                    raise Refused(f"{said}; {exc}") from None
                raise Unreachable(str(exc)) from None

        try:
            self._retry("push", call)
        except Refused as exc:
            # git's line for the ref first: a terminal shows a fault's first 200 characters or so.
            raise Fault("push_refused", f"push: {exc}; the forge refused the push to {branch}, most likely because "
                        "the branch there has commits this run did not make (an old pull request may hold it)") from None

    def pull_request(self, name: str, branch: str, base: str, title: str, body: str, *, draft: bool = False) -> dict:
        """The open pull request for the branch: opened if there is none (as a draft when asked), and if there is one,
        given this title and body and made a draft or ready as asked: a run given feedback carries on in it. Never
        merged."""

        def call() -> dict:
            # Look again on every attempt: a call that succeeded but whose reply was lost must be found, not repeated.
            found = self._find(name, branch)
            if found is not None:
                self._rewrite(name, found, title, body, draft)
                return {"number": found["number"], "url": found["url"], "opened": False}
            return {**self._open(name, branch, base, title, body, draft), "opened": True}

        return self._retry("the pull request", call)


class GitHub(Forge):
    """GitHub, through git over HTTPS and the `gh` login already on the host."""

    def pull_address(self, name: str, url: object) -> bool:
        # GitHub's owner and repository names are the same whatever their case, and gh gives them as GitHub spells them.
        return isinstance(url, str) and re.fullmatch(rf"https://github\.com/(?i:{re.escape(name)})/pull/[1-9][0-9]*",
                                                     url) is not None

    def _url(self, name: str) -> str:
        return f"https://github.com/{name}.git"

    def _host(self) -> str | None:
        return "github.com"

    def _git_options(self) -> list[str]:
        return ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]

    def _gh_bytes(self, *args: str) -> bytes:
        """The one place `gh` is run. Bytes, so that a caller that needs a file exactly is not given a translation."""
        try:
            proc = subprocess.run(["gh", *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=self._timeout)
        except subprocess.TimeoutExpired:
            raise Unreachable(f"gh {' '.join(args[:2])} timed out after {self._timeout:g} seconds") from None
        except FileNotFoundError:
            raise Fault("misconfigured", "gh is not installed") from None
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", "replace").strip()[-300:]
            raise Unreachable(f"gh {' '.join(args[:2])} failed: {stderr}")
        return proc.stdout

    def _gh(self, *args: str) -> str:
        return self._gh_bytes(*args).decode("utf-8", "replace")

    def actions_enabled(self, name: str) -> bool | None:
        """Whether GitHub Actions is switched on for the repo. None when it cannot be asked."""
        try:
            return json.loads(self._gh("api", f"repos/{name}/actions/permissions")).get("enabled") is True
        except (Unreachable, Fault, ValueError, AttributeError):
            return None

    def read_file(self, name: str, base: str, path: str) -> str | None:
        """A file's text on the base branch exactly as stored, or None when it is not there. Asked once: `check`
        must not wait. An image's name is a hash of this text, so no line ending or encoding may be changed."""
        where = f"repos/{name}/contents/{urllib.parse.quote(path, safe='/')}?ref={urllib.parse.quote(base, safe='')}"
        try:
            raw = self._gh_bytes("api", "-H", "Accept: application/vnd.github.raw", where)
        except Unreachable as exc:
            if "HTTP 404" in str(exc):
                return None
            raise
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            raise Unreachable(f"{path} on the base branch is not UTF-8 text") from None

    def pr_state(self, name: str, branch: str) -> str | None:
        """Where the branch's pull request stands: open, merged or closed, or None when it has none. An open one
        counts before a merged one, and a merged one before a closed one. Asked once: starting a run must not wait."""
        try:
            listed = json.loads(self._gh("pr", "list", "--repo", name, "--head", branch, "--state", "all",
                                         "--json", "state"))
        except ValueError:
            listed = None
        if not isinstance(listed, list) or not all(isinstance(each, dict) and isinstance(each.get("state"), str)
                                                   for each in listed):
            raise Unreachable("gh pr list answered with something that cannot be read")   # not "no pull request"
        states = {each["state"].lower() for each in listed}
        return next((each for each in ("open", "merged", "closed") if each in states), None)

    def _login_ok(self) -> bool:
        try:
            return subprocess.run(["gh", "auth", "status"], capture_output=True, stdin=subprocess.DEVNULL,
                                  timeout=self._timeout).returncode == 0
        except subprocess.TimeoutExpired:
            return True   # no answer is not a rejection; the call is retried

    def _find(self, name: str, branch: str) -> dict | None:
        listed = json.loads(self._gh("pr", "list", "--repo", name, "--head", branch, "--state", "open",
                                     "--json", "number,url,isDraft"))
        return ({"number": listed[0]["number"], "url": listed[0]["url"], "draft": listed[0].get("isDraft") is True}
                if listed else None)

    def _rewrite(self, name: str, found: dict, title: str, body: str, draft: bool) -> None:
        number = str(found["number"])
        with tempfile.NamedTemporaryFile("w", suffix=".md") as file:
            file.write(body)
            file.flush()
            self._gh("pr", "edit", number, "--repo", name, "--title", title, "--body-file", file.name)
        if found["draft"] != draft:
            self._gh("pr", "ready", number, "--repo", name, *(["--undo"] if draft else []))

    def _open(self, name: str, branch: str, base: str, title: str, body: str, draft: bool) -> dict:
        with tempfile.NamedTemporaryFile("w", suffix=".md") as file:
            file.write(body)
            file.flush()
            url = self._gh("pr", "create", "--repo", name, "--head", branch, "--base", base, "--title", title,
                           *(["--draft"] if draft else []), "--body-file", file.name).strip().splitlines()[-1]
        number = url.rstrip("/").rsplit("/", 1)[-1]
        if not (url.startswith("https://") and "/pull/" in url and number.isdigit()):
            raise ForgeError(f"gh pr create did not print a pull request URL: {url[:200]}")
        return {"number": int(number), "url": url}


    # pipelines: gate. airlock starts nothing on GitHub: it reads the runs the repository's own push workflows
    # started. Each call is asked once and raises Unreachable when GitHub cannot be asked or its answer read; the
    # pipeline stage turns that into a stop for a person, never a pass or a fail.

    def _api_json(self, path: str, kind: type) -> Any:
        try:
            raw = self._gh_bytes("api", path)
        except Unreachable as exc:
            raise _refused(exc) from None
        try:
            found = json.loads(raw)
        except (ValueError, RecursionError):
            found = None
        if not isinstance(found, kind):
            raise Unreachable("gh api answered with something that cannot be read")
        return found

    def push_runs(self, name: str, branch: str, commit: str) -> list[Run]:
        """The workflow runs a push of the commit to the branch started, oldest first: each one's id and workflow
        name. A run for another commit, branch or event is left out, whatever GitHub's filter gave."""
        query = urllib.parse.urlencode({"head_sha": commit, "branch": branch, "event": "push", "per_page": 100})
        got = self._api_json(f"repos/{name}/actions/runs?{query}", dict)
        listed = got.get("workflow_runs")
        if not isinstance(listed, list) or not isinstance(got.get("total_count", 0), int):
            raise Unreachable("gh api answered with runs that cannot be read")
        if got.get("total_count", 0) > 100 or len(listed) > 100:
            raise TooMany("the push started more than 100 workflow runs")
        runs = []
        for each in listed:
            if not (isinstance(each, dict) and _whole(each.get("id"))):
                raise Unreachable("gh api answered with a run that cannot be read")
            if (each.get("head_sha"), each.get("head_branch"), each.get("event")) != (commit, branch, "push"):
                continue
            runs.append(Run(each["id"], _workflow(each)))
        return sorted(runs, key=lambda each: each.id)

    def run_state(self, name: str, run: int, commit: str) -> str:
        """running (in progress), queued (any other status on the way), success (or neutral), failed (failure or
        timed_out), gone (GitHub has no run by that id), or GitHub's other conclusion word from a fixed list. Only
        those words are kept."""
        try:
            got = self._api_json(f"repos/{name}/actions/runs/{int(run)}", dict)
        except Unreachable as exc:
            if re.search(r"\(HTTP 404\)", str(exc)):
                return "gone"
            raise
        if got.get("head_sha") != commit:
            raise Unreachable("gh api answered with a run that is not the commit's")
        if got.get("status") in RUN_ON_THE_WAY:
            return "running" if got["status"] == "in_progress" else "queued"
        if got.get("status") == "completed" and got.get("conclusion") in RUN_ENDS:
            return RUN_ENDS[got["conclusion"]]
        raise Unreachable("gh api answered with a run state that cannot be read")

    def run_jobs_failed(self, name: str, run: Run) -> list[Job]:
        """The run's failed jobs (failure or timed_out) in its latest attempt, oldest first: each one's id and name,
        the run's workflow, and its first failed step's name. Nothing else GitHub says about a job is kept."""
        listed: list = []
        for page in range(1, JOB_PAGES + 1):
            got = self._api_json(f"repos/{name}/actions/runs/{int(run.id)}/jobs?filter=latest&per_page=100"
                                 f"&page={page}", dict)
            if not isinstance(got.get("jobs"), list):
                raise Unreachable("gh api answered with jobs that cannot be read")
            listed += got["jobs"]
            if len(got["jobs"]) < 100:
                break
        else:
            raise TooMany(f"the run has more than {JOB_PAGES * 100} jobs")
        jobs = []
        for each in listed:
            if not (isinstance(each, dict) and _whole(each.get("id")) and isinstance(each.get("name"), str)):
                raise Unreachable("gh api answered with a job that cannot be read")
            if each.get("conclusion") in JOB_FAILED:
                jobs.append(Job(each["id"], each["name"], run.workflow, _failed_step(each.get("steps"))))
        return sorted(jobs, key=lambda job: job.id)

    def job_log(self, name: str, job: int, max_bytes: int) -> tuple[bytes, bool]:
        """The last max_bytes of a job's log, as bytes, and whether that is the whole log. GitHub answers with a
        short-lived address of one plain text file, which gh follows. A log longer than LOG_MAX is not kept. Nothing
        in it is decoded, unpacked or run here.

        A newer gh will not print an answer holding terminal escapes unless told to, and most logs hold colour codes;
        an older gh does not know the switch and prints such an answer anyway. The escapes never reach a worker:
        crossing takes them out."""
        path = f"repos/{name}/actions/jobs/{int(job)}/logs"
        try:
            return self._job_log(["gh", "api", "--allow-escape-sequences", path], max_bytes)
        except Unreachable as exc:
            if "allow-escape-sequences" not in str(exc) or "unknown flag" not in str(exc):
                raise
        return self._job_log(["gh", "api", path], max_bytes)

    def _job_log(self, args: list[str], max_bytes: int) -> tuple[bytes, bool]:
        deadline = time.monotonic() + self._timeout
        try:
            errors = tempfile.TemporaryFile()   # a file, never a pipe: what gh says can never fill and stall it
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=errors, stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            errors.close()
            raise Fault("misconfigured", "gh is not installed") from None
        tail, read = b"", 0
        try:
            assert proc.stdout is not None
            os.set_blocking(proc.stdout.fileno(), False)
            while True:
                if time.monotonic() > deadline:
                    raise Unreachable(f"gh api timed out after {self._timeout:g} seconds")
                try:
                    chunk = proc.stdout.read(1 << 16)
                except BlockingIOError:
                    chunk = None
                if chunk is None:
                    time.sleep(0.01)
                    continue
                if not chunk:
                    break
                read += len(chunk)
                if read > LOG_MAX:
                    raise Unreachable(f"the job's log is longer than {LOG_MAX // (1024 * 1024)} MB")
                tail = (tail + chunk)[-max_bytes:]
            try:
                code = proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise Unreachable(f"gh api timed out after {self._timeout:g} seconds") from None
            if code != 0:
                errors.seek(0)
                stderr = errors.read().decode("utf-8", "replace").strip()[-300:]
                raise _refused(Unreachable(f"gh api failed: {stderr}"))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()
            errors.close()
        return tail, read <= max_bytes

    def pipeline_address(self, name: str, url: object) -> bool:
        return isinstance(url, str) and re.fullmatch(
            rf"https://github\.com/{re.escape(name)}/actions/runs/[1-9][0-9]*", url) is not None

    def pipeline_url(self, name: str, run: int) -> str:
        """The address of the repository's workflow run by that id, made by airlock: nothing of GitHub's text."""
        return f"https://github.com/{name}/actions/runs/{int(run)}"


def _whole(value: object) -> bool:
    return type(value) is int and value > 0


def _workflow(run: dict) -> str:
    """A run's workflow name, as the repository's workflow file gives it. Never the run's title, which a commit
    message can set; the file's own name when the workflow has none."""
    named = run.get("name")
    if isinstance(named, str) and named.strip():
        return named
    path = run.get("path")
    return path.rsplit("/", 1)[-1] if isinstance(path, str) and path.strip() else "(unnamed)"


def _failed_step(steps: object) -> str | None:
    """The name of a job's first failed step, by number, or None when GitHub names none."""
    if not isinstance(steps, list):
        return None
    failed = [each for each in steps if isinstance(each, dict) and each.get("conclusion") == "failure"
              and type(each.get("number")) is int and isinstance(each.get("name"), str)]
    return min(failed, key=lambda each: each["number"])["name"] if failed else None


def _refused(exc: Unreachable) -> Unreachable:
    """A login or permission GitHub refused, said with the permission likely missing."""
    if REFUSED.search(str(exc)):
        return Unreachable(f"{exc}; the gh login needs the repo scope, or Actions: read on a fine-grained token")
    return exc


class Local(Forge):
    """A bare repository on this machine, for tests and trials. Its pull requests are lines in a file inside it."""

    def _url(self, name: str) -> str:
        return name

    def _requests(self, name: str) -> Path:
        return Path(name) / "airlock-pull-requests.json"

    def read_file(self, name: str, base: str, path: str) -> str | None:
        try:
            return gitio.show(Path(name), gitio.rev(Path(name), base), path)
        except gitio.GitError as exc:
            raise Unreachable(str(exc)) from None

    def _find(self, name: str, branch: str) -> dict | None:
        for each in self._entries(name):
            if each["branch"] == branch and each.get("state", "open") == "open":
                return {"number": each["number"], "url": each["url"], "draft": each.get("draft") is True}
        return None

    def _rewrite(self, name: str, found: dict, title: str, body: str, draft: bool) -> None:
        kept = self._entries(name)
        for each in kept:
            if each.get("number") == found["number"]:
                each.update(title=title, body=body, draft=draft)
        self._requests(name).write_text(json.dumps(kept, indent=2))

    def _entries(self, name: str) -> list[dict]:
        """The file's pull requests. A file that is not a list of them is said so, the way GitHub's answer is."""
        file = self._requests(name)
        try:
            kept = json.loads(file.read_text()) if file.is_file() else []
        except ValueError:
            kept = None
        if not isinstance(kept, list) or not all(isinstance(each, dict) and isinstance(each.get("branch"), str)
                                                 for each in kept):
            raise Unreachable("the local pull request file cannot be read")
        return kept

    def pr_state(self, name: str, branch: str) -> str | None:
        """Merged once the branch is in its base branch, as a person's merge leaves it; otherwise what the file says,
        open unless its entry says closed. A branch that is gone counts by its entry alone."""
        mine = [each for each in self._entries(name) if each["branch"] == branch]
        try:
            tip = gitio.rev(Path(name), f"refs/heads/{branch}")
        except gitio.GitError:
            tip = None
        for base in {each.get("base") for each in mine if isinstance(each.get("base"), str)} if tip else ():
            try:
                if gitio.is_ancestor(Path(name), tip, gitio.rev(Path(name), f"refs/heads/{base}")):
                    return "merged"
            except gitio.GitError:
                pass   # a base branch that is gone merges nothing
        states = {each.get("state", "open") for each in mine}
        return next((each for each in ("open", "merged", "closed") if each in states), None)

    def _open(self, name: str, branch: str, base: str, title: str, body: str, draft: bool) -> dict:
        kept = self._entries(name)
        made = {"number": len(kept) + 1, "url": f"{name}#{len(kept) + 1}"}
        kept.append({**made, "branch": branch, "base": base, "title": title, "body": body, "draft": draft})
        self._requests(name).write_text(json.dumps(kept, indent=2))
        return made


class GitLab(Forge):
    """GitLab, on gitlab.com or another instance, through git over HTTPS and the `glab` login already on the host.
    Every call is `glab api`: the REST answers are the same on old and new GitLab, where `glab`'s own commands are
    not."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep, *, timeout: float = gitio.LIMIT,
                 host: str = "gitlab.com", pipelines: str = "on_pass") -> None:
        super().__init__(sleep, timeout=timeout)
        if not HOST.fullmatch(host):
            raise Fault("misconfigured", f"{host!r} is not a GitLab host name")   # the lane file checks it first
        self.host = host
        self.pipelines = pipelines

    def _url(self, name: str) -> str:
        return f"https://{self.host}/{name}.git"

    def _host(self) -> str | None:
        return self.host

    def _git_options(self) -> list[str]:
        return ["-c", "credential.helper=", "-c", "credential.helper=!glab auth git-credential"]

    def push_options(self) -> list[str]:
        # A worker's branch is pushed before the hidden tests have judged it: no pipeline runs it unless asked.
        return [] if self.pipelines == "run" else ["-o", "ci.skip"]

    def _project(self, name: str) -> str:
        return f"projects/{urllib.parse.quote(name, safe='')}"

    def _api(self, method: str, path: str, *, body_file: str | None = None) -> bytes:
        """The one place `glab api` is run. body_file is a JSON body, sent as it is so that nothing in it is
        converted. Bytes, as for `gh`."""
        args = ["api", "--hostname", self.host, "-X", method, path]
        if body_file is not None:
            args += ["--input", body_file, "-H", "Content-Type: application/json"]
        try:
            proc = subprocess.run(["glab", *args], capture_output=True, stdin=subprocess.DEVNULL, env=_quiet(),
                                  timeout=self._timeout)
        except subprocess.TimeoutExpired:
            raise Unreachable(f"glab api {method} timed out after {self._timeout:g} seconds") from None
        except FileNotFoundError:
            raise Fault("misconfigured", "glab is not installed") from None
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", "replace").strip()[-300:]
            raise Unreachable(f"glab api {method} failed: {stderr}")
        return proc.stdout

    def _sent(self, method: str, path: str, body: dict) -> bytes:
        """`_api` with a JSON body, written to a temporary file as `gh`'s bodies are."""
        with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
            file.write(json.dumps(body))
            file.flush()
            return self._api(method, path, body_file=file.name)

    def login_state(self) -> str:
        """Whether `glab` is logged in to the host: ok, rejected, missing (no glab), or unknown (no answer in time).
        What `glab auth status` prints is not kept."""
        try:
            done = subprocess.run(["glab", "auth", "status", "--hostname", self.host], capture_output=True,
                                  stdin=subprocess.DEVNULL, env=_quiet(), timeout=self._timeout)
        except subprocess.TimeoutExpired:
            return "unknown"
        except FileNotFoundError:
            return "missing"
        return "ok" if done.returncode == 0 else "rejected"

    def _login_ok(self) -> bool:
        return self.login_state() != "rejected"   # no answer is not a rejection; the call is retried

    def _ours(self, url: object) -> bool:
        """An address on this host, in printable characters only: it is printed and recorded."""
        return isinstance(url, str) and re.fullmatch(rf"https://{re.escape(self.host)}/[!-~]+", url) is not None

    @staticmethod
    def _iid(value: object) -> bool:
        return type(value) is int and value > 0

    def _listed(self, name: str, branch: str, state: str) -> list[dict]:
        """The branch's merge requests in the given state, from the project itself: one from a fork with a branch of
        the same name is not airlock's. Unreachable when the answer is not a list of merge requests."""
        where = (f"{self._project(name)}/merge_requests?source_branch={urllib.parse.quote(branch, safe='')}"
                 f"&state={state}&per_page=100")
        try:
            listed = json.loads(self._api("GET", where))
        except (ValueError, RecursionError):
            listed = None
        if not isinstance(listed, list) or not all(isinstance(each, dict) for each in listed):
            raise Unreachable("glab api answered with something that cannot be read")
        return [each for each in listed if each.get("source_project_id") == each.get("target_project_id")]

    def _find(self, name: str, branch: str) -> dict | None:
        listed = self._listed(name, branch, "opened")
        if not listed:
            return None
        first = listed[0]
        if not (self._iid(first.get("iid")) and self._ours(first.get("web_url"))):
            raise Unreachable("glab api answered with a merge request that cannot be read")
        return {"number": first["iid"], "url": first["web_url"], "draft": first.get("draft") is True}

    @staticmethod
    def _titled(title: str, draft: bool) -> str:
        """GitLab marks a draft by the title's prefix. The engine's own title is kept; the prefix is never doubled."""
        return f"Draft: {title}" if draft and not title.startswith("Draft: ") else title

    def _rewrite(self, name: str, found: dict, title: str, body: str, draft: bool) -> None:
        # One call sets both the words and the draft state: the prefix is in the title. GitLab answers with the merge
        # request; anything else is not taken for done, and the call, safe to repeat, is retried.
        try:
            made = json.loads(self._sent("PUT", f"{self._project(name)}/merge_requests/{int(found['number'])}",
                                         {"title": self._titled(title, draft), "description": body}))
        except (ValueError, RecursionError):
            made = None
        if not (isinstance(made, dict) and made.get("iid") == found["number"] and self._iid(made.get("iid"))):
            raise Unreachable("glab api did not answer the rewrite with the merge request")

    def _open(self, name: str, branch: str, base: str, title: str, body: str, draft: bool) -> dict:
        try:
            made = json.loads(self._sent("POST", f"{self._project(name)}/merge_requests",
                                         {"source_branch": branch, "target_branch": base,
                                          "title": self._titled(title, draft), "description": body}))
        except (ValueError, RecursionError):
            made = None
        if not (isinstance(made, dict) and self._iid(made.get("iid")) and self._ours(made.get("web_url"))):
            raise ForgeError(f"glab api did not answer with a merge request on {self.host}")
        return {"number": made["iid"], "url": made["web_url"]}

    def pr_state(self, name: str, branch: str) -> str | None:
        """Where the branch's merge request stands: open, merged or closed, or None when it has none. GitLab's
        locked (a merge under way) counts as open. An open one counts before a merged one, and a merged one before a
        closed one. Asked once: starting a run must not wait."""
        named = {"opened": "open", "locked": "open", "merged": "merged", "closed": "closed"}
        listed = self._listed(name, branch, "all")
        if not all(isinstance(each.get("state"), str) and each["state"] in named for each in listed):
            raise Unreachable("glab api answered with something that cannot be read")   # not "no merge request"
        states = {named[each["state"]] for each in listed}
        return next((each for each in ("open", "merged", "closed") if each in states), None)

    def pipeline_for(self, name: str, branch: str, commit: str) -> dict | None:
        """Under on_pass: the pipeline already made for the commit (opening the merge request may have made one),
        looked for PIPELINE_LOOKS times; else one started on the branch's open merge request, else on the branch.
        A record GitLab made for a push with ci.skip, `skipped`, is not one. A start whose answer was lost may have
        made one, so it is looked for again before the branch's is started. The address is airlock's own, built from
        the pipeline's number. Under skip or run: None, nothing asked. Never raises."""
        if self.pipelines != "on_pass":
            return None
        found = self._looked(name, commit, PIPELINE_LOOKS)
        if found is not False:
            return {"url": None, "why": PIPELINE_WHY["unasked"]} if found is None else {"url": found, "started": False}
        try:
            opened = self._find(name, branch)
        except (Unreachable, Fault, OSError):
            opened = None   # the branch's own pipeline will do
        why = "refused"
        for where in ([f"merge_requests/{int(opened['number'])}/pipelines"] if opened else []) + [
                f"pipeline?ref={urllib.parse.quote(branch, safe='')}"]:
            if where.startswith("pipeline?") and why == "unread":
                # The merge request's may have been made: look once more, and start nothing if that cannot be known.
                again = self._looked(name, commit, 1)
                if again is None:
                    return {"url": None, "why": PIPELINE_WHY["unread"]}
                if again is not False:
                    return {"url": again, "started": True}
            try:
                made = json.loads(self._api("POST", f"{self._project(name)}/{where}"))
            except Unreachable as exc:
                # GitLab's plain no (a 4xx, the status glab ends on) made nothing; anything else may have made one.
                why = "refused" if re.search(r"\(HTTP 4[0-9][0-9]\)\s*$", str(exc)) else "unread"
                continue
            except (Fault, OSError):
                continue
            except (ValueError, RecursionError):
                made = None
            if isinstance(made, dict) and self._iid(made.get("id")):
                return {"url": self._pipeline_url(name, made["id"]), "started": True}
            why = "unread"
        return {"url": None, "why": PIPELINE_WHY[why]}

    # pipelines: gate. Each call is asked once and raises Unreachable when GitLab cannot be asked or its answer read:
    # the pipeline stage turns that into a stop for a person, never a pass or a fail.

    def start_gate_pipeline(self, name: str, branch: str, commit: str) -> Gated:
        """Start the project's pipeline for the ticket's branch, whose tip is the commit, and give its number and kind.
        With the branch's merge request open, that is the merge request's pipeline: GitLab makes it a merged-results
        one when the project has those on. With none open, a branch pipeline. The number is None when GitLab gives its
        plain no (a 400): the project starts nothing of that kind, which is then the kind asked for."""
        opened = self._find(name, branch)
        if opened is None:
            where, kind = f"pipeline?ref={urllib.parse.quote(branch, safe='')}", "branch"
        else:
            where, kind = f"merge_requests/{int(opened['number'])}/pipelines", "merge_request"
        try:
            raw = self._api("POST", f"{self._project(name)}/{where}")
        except Unreachable as exc:
            # GitLab's plain no to the request itself: no ref, or nothing in the configuration runs for it. A login
            # refused, a permission or a rate limit (401, 403, 429) is GitLab that could not be asked.
            if re.search(r"\(HTTP 400\)\s*$", str(exc)):
                return Gated(None, kind)
            raise
        made = self._json(raw, dict)
        if not self._iid(made.get("id")):
            raise Unreachable("glab api answered with a pipeline that cannot be read")
        if opened is None:
            if made.get("sha") != commit:
                raise Unreachable("glab api answered with a pipeline that is not the commit's")
            return Gated(made["id"], "branch")
        number = int(opened["number"])
        ref = made.get("ref")
        if ref == f"refs/merge-requests/{number}/head" and made.get("sha") == commit:
            return Gated(made["id"], "merge_request")
        if ref == f"refs/merge-requests/{number}/merge" and self._head(name, number) == commit:
            # Its sha is GitLab's throwaway merge, never the tip: the merge request's head must be.
            return Gated(made["id"], "merged_result")
        raise Unreachable("glab api answered with a pipeline that is not for the commit's merge request")

    def _head(self, name: str, number: int) -> object:
        """The merge request's head commit, as GitLab has it now."""
        return self._json(self._api("GET", f"{self._project(name)}/merge_requests/{number}"), dict).get("sha")

    def pipeline_state(self, name: str, number: int) -> str:
        """success, failed, canceled, skipped, running, queued (any other state on the way), or gone (GitLab has none
        by that number). Only the state word is kept, read against a fixed list."""
        try:
            raw = self._api("GET", f"{self._project(name)}/pipelines/{int(number)}")
        except Unreachable as exc:
            if re.search(r"\(HTTP 404\)\s*$", str(exc)):
                return "gone"
            raise
        status = self._json(raw, dict).get("status")
        if status in PIPELINE_ENDS:
            return status
        if status in PIPELINE_ON_THE_WAY:
            return "running" if status == "running" else "queued"
        raise Unreachable("glab api answered with a pipeline state that cannot be read")

    def failed_jobs(self, name: str, number: int) -> list[Job]:
        """The pipeline's failed jobs, in the order they were made: each one's number, name and stage. Nothing
        else GitLab says about a job is kept."""
        listed: list = []
        for page in range(1, JOB_PAGES + 1):
            got = self._json(self._api("GET", f"{self._project(name)}/pipelines/{int(number)}/jobs"
                                              f"?scope%5B%5D=failed&per_page=100&page={page}"), list)
            listed += got
            if len(got) < 100:
                break
        else:
            raise Unreachable(f"the pipeline has more than {JOB_PAGES * 100} failed jobs")
        jobs = []
        for each in listed:
            if not (isinstance(each, dict) and self._iid(each.get("id")) and isinstance(each.get("name"), str)
                    and isinstance(each.get("stage"), str)):
                raise Unreachable("glab api answered with a job that cannot be read")
            if each.get("status") == "failed":
                jobs.append(Job(each["id"], each["name"], each["stage"]))
        return sorted(jobs, key=lambda job: job.id)

    def job_trace(self, name: str, job: int, max_bytes: int) -> tuple[bytes, bool]:
        """The last max_bytes of a job's log, as bytes, and whether that is the whole log. Nothing in it is decoded
        or run here."""
        raw = self._api("GET", f"{self._project(name)}/jobs/{int(job)}/trace")
        return raw[-max_bytes:], len(raw) <= max_bytes

    @staticmethod
    def _json(raw: bytes, kind: type) -> Any:
        try:
            found = json.loads(raw)
        except (ValueError, RecursionError):
            found = None
        if not isinstance(found, kind):
            raise Unreachable("glab api answered with something that cannot be read")
        return found

    def pipeline_address(self, name: str, url: object) -> bool:
        return isinstance(url, str) and re.fullmatch(
            rf"https://{re.escape(self.host)}/{re.escape(name)}/-/pipelines/[1-9][0-9]*", url) is not None

    def pull_address(self, name: str, url: object) -> bool:
        return isinstance(url, str) and re.fullmatch(
            rf"https://{re.escape(self.host)}/{re.escape(name)}/-/merge_requests/[1-9][0-9]*", url) is not None

    def pipeline_url(self, name: str, number: int) -> str:
        """The address of the project's pipeline by that number, made by airlock."""
        return self._pipeline_url(name, number)

    def _pipeline_url(self, name: str, number: int) -> str:
        """A pipeline's address, made by airlock from its number: nothing of GitLab's text goes into a body."""
        return f"https://{self.host}/{name}/-/pipelines/{number}"

    def _looked(self, name: str, commit: str, times: int) -> str | None | bool:
        """The address of a pipeline made for the commit, looked for up to `times` times; False when every look
        found none, None when the last look could not be made or read."""
        found: str | None | bool = None
        for look in range(times):
            if look:
                self._sleep(PIPELINE_WAIT)
            try:
                found = self._pipeline_at(name, commit) or False
            except (Unreachable, Fault, OSError):
                found = None
                continue
            if found:
                return found
        return found

    def _pipeline_at(self, name: str, commit: str) -> str | None:
        """The address of a pipeline GitLab made for the commit on any ref (a merge request's is on its own), not
        counting a skipped one. Unreachable when the answer cannot be read."""
        try:
            listed = json.loads(self._api("GET", f"{self._project(name)}/pipelines"
                                                 f"?sha={urllib.parse.quote(commit)}&per_page=100"))
        except (ValueError, RecursionError):
            listed = None
        if not (isinstance(listed, list) and all(isinstance(each, dict) and isinstance(each.get("status"), str)
                                                 for each in listed)):
            raise Unreachable("glab api answered with pipelines that cannot be read")
        for each in listed:
            if each["status"] != "skipped":
                if not self._iid(each.get("id")):
                    raise Unreachable("glab api answered with a pipeline that cannot be read")
                return self._pipeline_url(name, each["id"])
        return None

    def read_file(self, name: str, base: str, path: str) -> str | None:
        """A file's text on the base branch exactly as stored, or None when it is not there. Asked once: `check`
        must not wait. An image's name is a hash of this text, so no line ending or encoding may be changed."""
        if any(part in ("", ".", "..") for part in path.split("/")):
            raise Unreachable(f"{path!r} is not a plain path to a file")   # a dot part could be folded into the address
        where = (f"{self._project(name)}/repository/files/{urllib.parse.quote(path, safe='')}/raw"
                 f"?ref={urllib.parse.quote(base, safe='')}")
        try:
            raw = self._api("GET", where)
        except Unreachable as exc:
            if "404 File Not Found" in str(exc):   # a missing branch or project is "Commit" or "Project Not Found"
                return None
            raise
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            raise Unreachable(f"{path} on the base branch is not UTF-8 text") from None

    def _settings(self, name: str) -> dict:
        """The project's settings, as GitLab gives them. Unreachable when the answer is not a project."""
        try:
            project = json.loads(self._api("GET", self._project(name)))
        except (ValueError, RecursionError):
            project = None
        if not isinstance(project, dict):
            raise Unreachable("glab api answered with a project that cannot be read")
        return project

    @staticmethod
    def _ci_from(project: dict) -> dict:
        level, jobs = project.get("builds_access_level"), project.get("jobs_enabled")   # jobs_enabled: older GitLab
        enabled = level != "disabled" if isinstance(level, str) else jobs if isinstance(jobs, bool) else None
        # Only a setting that is there and empty means the default: one that is not there is not known.
        path = project.get("ci_config_path", False)
        config = (path or GITLAB_CI) if path is None or isinstance(path, str) else None
        return {"enabled": enabled, "config_path": config}

    def ci_settings(self, name: str) -> dict:
        """Whether pipelines are switched on for the project, and the path of its configuration: the project's own
        setting, or .gitlab-ci.yml when it sets none. Either is None when it cannot be asked, never a guess."""
        try:
            return self._ci_from(self._settings(name))
        except (Unreachable, Fault):
            return self._ci_from({})

    def ci_rule(self, name: str, clone: Path, base_commit: str) -> dict | None:
        """The project's configuration file, every file it brings in with `include: local:`, and .gitlab-ci.yml
        always: a change of settings would otherwise make a worker's file live. A path that names another project
        (`@`) or an address (`://`) gives no file. Not guessed: a project that cannot be asked stops the run."""
        def asked() -> str:
            config = self._ci_from(self._settings(name))["config_path"]
            if config is None:
                raise Unreachable("glab api answered with a project that does not say where its configuration is")
            return config

        config = self._retry("the CI settings", asked)
        own = _rooted(config) if "@" not in config and "://" not in config else None
        files, folders = _ci_files(clone, base_commit, [each for each in (own, GITLAB_CI) if each])
        return {"forge": "gitlab", "folders": sorted(folders), "files": sorted(files)}


def _quiet() -> dict[str, str]:
    """The host's environment for `glab`, without its switch for printing each request and reply: an error's words
    are kept in a fault."""
    return {key: value for key, value in os.environ.items() if key != "GLAB_DEBUG_HTTP"}


def _rooted(path: str) -> str:
    """A path in the repository as GitLab reads one: from its top, with or without a leading slash; no . part."""
    return "/".join(part for part in path.split("/") if part not in ("", "."))


class _Lenient(yaml.SafeLoader):
    """safe_load's loader, with any tag it does not know (GitLab's `!reference`, say) read as TAGGED, so that such
    a tag does not stop the includes being followed. Still no object is built."""


TAGGED = object()   # what a value under a tag the loader does not know is read as
_Lenient.add_constructor(None, lambda loader, node: TAGGED)


def _locals(given: object) -> list[str] | None:
    """The local paths of one `include:` value, as written: a string, a map, or a list of them. None when it cannot
    be read as one. project, remote, template, component and a child's artifact are not in this repository: no
    commit can change them."""
    if given is None:
        return []
    found: list[str] = []
    for each in given if isinstance(given, list) else [given]:
        if isinstance(each, str):
            if "://" not in each:   # a bare string is local unless it is an address
                found.append(each)
        elif isinstance(each, dict):
            if "local" in each:
                if not isinstance(each["local"], str):
                    return None
                found.append(each["local"])
        else:
            return None
    return found


def _includes(text: str) -> list[str] | None:
    """The `include: local:` paths of a configuration, and of every job's child pipeline (`trigger: include:`), as
    written; None when it cannot be read as one."""
    if len(text.encode()) > CONFIG_MAX:
        return None
    try:
        documents = list(yaml.load_all(text, Loader=_Lenient))   # a SafeLoader: no object is ever built
    except (yaml.YAMLError, RecursionError, ValueError):
        return None
    # A file with a `spec:` header is two documents, and the configuration is the second. Any other file of more
    # than one document is not one GitLab is known to read the same way: it is unreadable.
    if len(documents) == 2 and isinstance(documents[0], dict) and "spec" in documents[0]:
        document = documents[1]
    elif len(documents) > 1:
        return None
    else:
        document = documents[0] if documents else None
    if not isinstance(document, dict):
        return []
    found = _locals(document.get("include"))
    for job in document.values():
        trigger = job.get("trigger") if isinstance(job, dict) else None
        if found is not None and isinstance(trigger, dict) and "include" in trigger:
            more = _locals(trigger["include"])
            found = None if more is None else found + more
    return found


def _ci_files(clone: Path, base: str, roots: list[str]) -> tuple[set[str], set[str]]:
    """The files and folders a set of configurations reaches at the base commit, read from the host's own clone,
    INCLUDE_DEPTH deep. An include written as a glob or with a variable gives its folder; one with a `..` part, or
    a file at the depth limit that includes more, gives everything. One that cannot be parsed gives itself, and for
    every `local:` a plain search finds, its folder (or, at the top, the file): erring towards refusing. An empty
    folder is the whole repository."""
    files: set[str] = set()
    folders: set[str] = set()
    queue = [(root, 0) for root in roots]
    while queue:
        path, depth = queue.pop(0)
        if path in files:
            continue
        files.add(path)
        if ".." in path.split("/"):
            folders.add("")   # it could name any file
            continue
        text = gitio.show(clone, base, path)
        if text is None:
            continue   # not there at the base, or not a file: guarded as a path all the same
        found = _includes(text)
        if depth >= INCLUDE_DEPTH:
            if found != []:
                folders.add("")   # it brings in more than is followed
            continue
        for each in found if found is not None else ["".join(groups) for groups in LOCAL_TEXT.findall(text)]:
            plain = _rooted(each)
            if ".." in plain.split("/"):
                folders.add("")
            elif "*" in each or "$" in each:   # a glob, or a variable: GitLab chooses the file when it runs
                cut = min(at for at in (each.find("*"), each.find("$")) if at >= 0)
                head = _rooted(each[:cut].rpartition("/")[0])
                folders.add(f"{head}/" if head else "")   # at the top, everything
            elif found is None and "/" in plain:
                folders.add(plain.rpartition("/")[0] + "/")
            elif plain:
                queue.append((plain, depth + 1))
    return files, folders


def for_repo(repo: Repo, sleep: Callable[[float], None] = time.sleep, *, timeout: float = gitio.LIMIT) -> Forge:
    if repo.forge == "gitlab":
        return GitLab(sleep, timeout=timeout, host=repo.gitlab_host, pipelines=repo.pipeline_rule)
    return {"github": GitHub, "local": Local}[repo.forge](sleep, timeout=timeout)
