"""Where the repo lives: clone it, push a ticket's branch, open its pull request. The host does this, never a sandbox."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from . import gitio
from .faults import Fault
from .lanes import Repo

DELAYS = (30, 120, 300)   # seconds before the first, second and third retry of a call that could not reach the forge
T = TypeVar("T")


class Unreachable(Exception):
    """One call to the forge did not succeed."""


class ForgeError(RuntimeError):
    """The forge answered, but not with what was expected. Not retried."""


class Forge:
    def __init__(self, sleep: Callable[[float], None] = time.sleep, *, timeout: float = gitio.LIMIT) -> None:
        self._sleep = sleep
        self._timeout = timeout  # seconds one git or gh call may run

    # What a kind of forge supplies.
    def _url(self, name: str) -> str: raise NotImplementedError
    def _git_options(self) -> list[str]: return []
    def _login_ok(self) -> bool: return True
    def _find(self, name: str, branch: str) -> dict | None: raise NotImplementedError
    def _open(self, name: str, branch: str, base: str, title: str, body: str, draft: bool) -> dict:
        raise NotImplementedError
    def _rewrite(self, name: str, found: dict, title: str, body: str, draft: bool) -> None: raise NotImplementedError

    def read_file(self, name: str, base: str, path: str) -> str | None: raise NotImplementedError
    def pr_state(self, name: str, branch: str) -> str | None: raise NotImplementedError

    def _retry(self, what: str, call: Callable[[], T]) -> T:
        """Make the call; retry only it, not the stage. git cannot tell a rejected login from no network, so ask."""
        for delay in (*DELAYS, None):
            try:
                return call()
            except Unreachable as exc:
                if not self._login_ok():
                    raise Fault("login_rejected", f"{what}: the forge rejected the login") from None
                if delay is None:
                    raise Fault("forge_unreachable", f"{what}: {exc}") from None
                self._sleep(delay)
        raise AssertionError("unreachable")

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
        """Push one branch. Never forced: a push that would rewrite the branch is refused by the forge."""
        ref = f"refs/heads/{branch}"
        self._retry("push", lambda: self._git("push", "--quiet", self._url(name), f"{ref}:{ref}", cwd=clone))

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

    def _url(self, name: str) -> str:
        return f"https://github.com/{name}.git"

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


def for_repo(repo: Repo, sleep: Callable[[float], None] = time.sleep, *, timeout: float = gitio.LIMIT) -> Forge:
    if repo.forge == "gitlab":
        raise Fault("misconfigured", "gitlab is not built yet")
    return {"github": GitHub, "local": Local}[repo.forge](sleep, timeout=timeout)
