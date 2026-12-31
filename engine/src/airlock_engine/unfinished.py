"""Keeps the work of a worker that a limit stopped (airlock-lab design note
2026-12-31-airlock-keep-work-over-budget-design.md, parts 1, 2 and 5). The sandbox is the only place that work exists,
and it is deleted as soon as the worker is stopped: before that, what it had not committed is committed there, and the
commits come out as bundles. On the host they pass the same checks as any attempt's, or go no further."""
from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from airlock_sandbox.openshell import SandboxError

from . import gitio
from .ledger import Event

TAKE_S = 50    # the longest the taking out may hold up the deletion; with the stop itself, under two minutes
EVENT = "work_kept"
LIMITS = ("over_budget", "usage_limit", "daily_limit")   # the faults after which a worker's work is taken out
LOST = "the unfinished work could not be taken out"
# Why what the worker had not committed, or all it had, is not on the branch: fixed words, by what refused it.
LEFT_OUT = {"credential": "it held the credential", "workflows": "it changes the project's CI",
            "protected": "it changes a path the lane protects", "words": "it holds a word the lane refuses",
            "bundle": "git would not take it"}


class Saving:
    """The taking out, once for one worker. `take` is called by whoever stops the worker, once it has ended, and before
    its sandbox is deleted; it never raises, and never holds the deletion up for longer than TAKE_S."""

    def __init__(self, session, base: str, folder: Path) -> None:
        self._session, self._base, self._folder = session, base, folder
        self._lock = threading.Lock()
        self._over = False
        self.tried = False
        self.lost = False                # the sandbox did not answer, or not in time
        self.own: Path | None = None     # the worker's own commits, whole on the host
        self.all: Path | None = None     # those and the commit of what it had not committed

    def take(self) -> None:
        if self.tried:
            return
        self.tried = True
        thread = threading.Thread(target=self._take, name="airlock-unfinished", daemon=True)
        thread.start()
        thread.join(TAKE_S)
        with self._lock:
            self._over = True   # what comes later than this is not whole, or not of a sandbox that still stood
            self.lost = self.lost or thread.is_alive()

    def scan(self, clone: Path, before: str, after: str) -> str | None:
        """Whether the commits hold the credential: read on the host, so the sandbox may be gone by then."""
        return self._session.scan(clone, before, after)

    def _have(self, which: str, file: Path) -> None:
        with self._lock:
            if not self._over and file.exists():
                setattr(self, which, file)

    def _take(self) -> None:
        """The worker's own commits first: they are safe on the host before anything new is asked of its git."""
        try:
            self._folder.mkdir(parents=True, exist_ok=True)
            own, everything = self._folder / "own.bundle", self._folder / "all.bundle"
            if self._session.pull_commits(own, self._base, timeout=TAKE_S) is not None:
                self.lost = True   # too large, or a repository the worker broke
                return
            self._have("own", own)
            if self._session.commit_rest(timeout=TAKE_S):
                if self._session.pull_commits(everything, self._base, timeout=TAKE_S) is not None:
                    self.lost = True
                self._have("all", everything)
        except (SandboxError, OSError, ValueError):
            self.lost = True


@dataclass(frozen=True)
class Kept:
    """What of the work is on the ticket's branch now, in the host's clone."""
    before: str
    after: str | None              # the branch's new tip; None when nothing was kept
    unfinished: str | None = None  # of that, the commit airlock made of what was not committed
    left_out: str | None = None    # a key of LEFT_OUT: why some of it, or all of it, is not there
    lost: bool = False             # some of it, or all of it, never left the sandbox

    def listed(self) -> dict:
        return {"before": self.before, "commit": self.after, "unfinished": self.unfinished, "left_out": self.left_out,
                "lost": self.lost}


def bring_in(saving: Saving, clone: Path, branch: str, scan: Callable[[Path, str, str], str | None],
             refused: Callable[[str, str], str | None]) -> Kept:
    """Put what was taken out on the branch: all of it, or the worker's own commits when the rest is refused. `scan` says
    whether the commits hold the credential, and `refused` which of the lane's checks turns them down, for the
    commits between two ids."""
    before, tip, why = gitio.rev(clone, branch), None, None
    unfinished = None
    for which, file in (("own", saving.own), ("all", saving.all)):   # in this order: git takes a commit once
        if file is None:
            continue
        after = gitio.fetch_bundle(clone, file, base=before)
        if after is None or after == before or not gitio.is_ancestor(clone, before, after):
            why = "bundle"
            continue
        if scan(clone, before, after) is not None:
            gitio.forget_fetch(clone)
            file.unlink(missing_ok=True)
            why = "credential"
            continue
        if (said := refused(before, after)) is not None:
            why = said
            continue
        tip, why, unfinished = after, None, after if which == "all" else None
    if tip is not None:
        gitio.set_branch(clone, branch, tip)
    return Kept(before, tip, unfinished, why, saving.lost)


def on_branch(events: Iterable[Event]) -> dict | None:
    """The work a limit cut short that the ticket's branch ends in now, as the ledger has it; None when the branch ends in
    an attempt whose worker finished, in a version that was put back, or where it began."""
    found = None
    for event in events:
        body = event.body
        if event.kind == EVENT and isinstance(body.get("commit"), str):
            found = body
        elif event.kind == "stage_finished":
            output = body.get("output") if isinstance(body.get("output"), dict) else {}
            if (body.get("stage"), body.get("signal")) == ("collect", "new_commit") and not output.get("cut_short"):
                found = None
            elif (body.get("stage"), body.get("signal")) == ("restore", "restored"):
                found = None
    return found


def last(events: Iterable[Event]) -> dict | None:
    """The latest work_kept event's body, when no worker has worked since; None otherwise."""
    found = None
    for event in events:
        if event.kind == EVENT:
            found = event.body
        elif event.kind == "stage_started" and event.body.get("stage") == "implement":
            found = None
    return found


def line(body: dict) -> str:
    """What became of a stopped worker's work, in one line for the owner."""
    commit, unfinished = body.get("commit"), body.get("unfinished")
    if body.get("set_aside"):
        said = "the stopped worker's work was taken out, and is in the run's folder: an earlier attempt is delivered"
    elif isinstance(commit, str) and isinstance(unfinished, str):
        said = f"the stopped worker's work was kept: what it had not committed is in commit {unfinished[:12]}"
    elif isinstance(commit, str):
        said = f"the stopped worker's commits were kept, up to {commit[:12]}"
    elif body.get("lost"):
        return LOST
    elif body.get("left_out") in LEFT_OUT:
        said = "the stopped worker's work was not kept"
    else:
        return "the stopped worker had changed nothing"
    if (why := LEFT_OUT.get(body.get("left_out"))) is not None:
        said += f"; what is left out, because {why}" if commit else f", because {why}"
    elif body.get("lost"):
        said += "; the rest could not be taken out"
    return said
