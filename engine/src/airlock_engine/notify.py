"""Runs the lane file's receiver of run notifications. What it is given is view.py's; here is only how it is run.

The receiver never changes a run: no shell, the lane file's folder to work in, an environment of four names and
no credential, the JSON on standard input and then end of file, its output discarded, and at most LIMIT_S seconds
before its whole process group is killed. A failure is recorded, never raised."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from . import lanes, tickets, view

if TYPE_CHECKING:
    from .context import Context

LIMIT_S = 10                                 # seconds a receiver may take
RETRY_S = 60                                 # seconds before a notification that failed is sent once more
ENVIRONMENT = ("PATH", "HOME", "LANG", "TZ")  # all a receiver is given of the engine's environment


@dataclass(frozen=True)
class Sent:
    exit_status: int | None   # None when it was ended at its limit or never started
    timed_out: bool
    started: bool


def environment() -> dict[str, str]:
    """The receiver's whole environment: the four names, each only when the engine has it."""
    return {name: os.environ[name] for name in ENVIRONMENT if name in os.environ}


_UNSET = object()


def pinned(config: lanes.Config) -> Path | None:
    """The receiver's program as resolved now, if it passes its check: a run resolves it once, when it starts, and
    runs that file for every event, so a link re-pointed later is not followed."""
    if config.notify is None or lanes.notify_problems(config, missing=False):
        return None
    return lanes.receiver(config)


def send(config: lanes.Config, payload: dict, *, limit_s: float | None = None, program=_UNSET) -> Sent:
    """Hand one notification to the lane file's receiver. Never raises, but for an interrupt, which first ends the
    receiver's group. `program` is a pinned path (see pinned); left out, it is resolved now."""
    limit = LIMIT_S if limit_s is None else limit_s
    if program is _UNSET:
        program = lanes.receiver(config) if config.notify is not None else None
    if program is None:
        return Sent(None, False, False)
    data = json.dumps(payload, ensure_ascii=False).encode()
    try:
        process = subprocess.Popen([str(program), *config.notify.command[1:]], cwd=config.dir, env=environment(),
                                   stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
    except (OSError, ValueError):
        return Sent(None, False, False)
    try:
        process.communicate(data, timeout=limit)
        return Sent(process.returncode, False, True)
    except subprocess.TimeoutExpired:
        _end(process)
        return Sent(None, True, True)
    except BaseException:
        _end(process)   # Ctrl-C or SIGTERM: in a session of its own, the receiver would not hear them
        raise


def _end(process: subprocess.Popen) -> None:
    """Kill the receiver's whole group: a child it started cannot keep the run waiting, or outlive an interrupt."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        process.stdin.close()
    except OSError:
        pass
    process.wait()


def failure(kind: str, sent: Sent) -> dict:
    """notify_failed's body: which notification, and how it failed."""
    if not sent.started:
        return {"kind": kind, "started": False}
    if sent.timed_out:
        return {"kind": kind, "timed_out": True}
    return {"kind": kind, "exit_status": sent.exit_status}


class Notifier:
    """Tells the lane file's receiver of one run, after each event that is a sending point is in the ledger."""

    def __init__(self, config: lanes.Config, *, run_id: str, ticket: str, lane: str, ticket_path=None,
                 sleep: Callable[[float], None] = time.sleep,
                 start: Callable[[Callable[[], None]], None] | None = None) -> None:
        self.config, self.run_id, self.ticket, self.lane = config, run_id, ticket, lane
        self._sleep = sleep
        self._start = start or _thread   # how a second try is started: on a thread of its own, so the run goes on
        self.ticket_path = ticket_path   # None for a joint lane, which has no ticket and so no title
        self._facts: view.RunFacts | None = None
        self.program = pinned(config)    # the file run for every event of this run

    def facts(self) -> view.RunFacts:
        if self._facts is None:
            title = None
            if self.ticket_path is not None:
                try:
                    title = tickets.load(self.ticket_path).title
                except tickets.TicketError:
                    title = None
            self._facts = view.RunFacts(self.run_id, self.ticket, self.lane, title)
        return self._facts

    def tells(self, kind: str) -> bool:
        """Whether the lane file's receiver is told of this kind."""
        return self.config.notify is not None and kind in self.config.notify.events

    def after(self, ctx: Context, seq: int, kind: str, body: dict) -> None:
        """Called by Context.event once the event is written. Never raises."""
        if kind not in ("run_started", "stage_finished", "limit_near", "burn_rate", "graph_result") or self.config.notify is None:
            return
        try:
            events = ctx.ledger.events(self.run_id)
            event = replace(next(each for each in events if each.seq == seq), link=ctx.ledger.link(self.run_id, seq))
            if kind == "run_started":
                payload = view.started(self.facts(), event, events)
            elif kind == "limit_near":
                payload = view.limit_near(self.facts(), event, events)
            elif kind == "burn_rate":
                payload = view.burn_rate(self.facts(), event, events)
            elif kind == "stage_finished":
                payload = (view.attempt(self.facts(), event, events)
                           or view.handed_back(self.facts(), event, events))
            else:
                payload = view.ended(self.facts(), event, events, pipeline_ok=lambda url: _vouched(ctx, url),
                                     pull_ok=lambda url: _vouched_pull(ctx, url))
            if payload is None or payload["kind"] not in self.config.notify.events:
                return
            sent = send(self.config, payload, program=self.program)
            if _ok(sent):
                return
            # Most often the network, for a receiver that sends on: once more a minute later, without holding up the
            # run. Only if that fails too is the failure recorded.
            self._start(lambda: self._again(ctx.ledger, payload))
        except Exception as exc:
            try:
                ctx.ledger.add(self.run_id, "notify_failed", {"kind": None, "error": type(exc).__name__})
            except Exception:
                pass   # the run goes on whatever becomes of its notifications


    def _again(self, ledger, payload: dict) -> None:
        """The second and last try of a notification that failed. Never raises."""
        try:
            self._sleep(RETRY_S)
            sent = send(self.config, payload, program=self.program)
            if not _ok(sent):
                ledger.add(self.run_id, "notify_failed", failure(payload["kind"], sent))
        except Exception as exc:
            try:
                ledger.add(self.run_id, "notify_failed", {"kind": payload.get("kind"), "error": type(exc).__name__})
            except Exception:
                pass


def _ok(sent: Sent) -> bool:
    return sent.started and not sent.timed_out and sent.exit_status == 0


def _thread(work: Callable[[], None]) -> None:
    """Start work on a thread of its own. Not a daemon: the engine waits for it before it exits, at most a minute and
    the receiver's limit, so the last notification of a run is not lost."""
    threading.Thread(target=work, name="airlock-notify-again").start()


def _vouched(ctx: Context, url: str) -> bool:
    """Whether the lane's forge makes that address. A joint lane delivers nothing, so has no pipeline to send."""
    repo = getattr(ctx.lane, "repo", None)
    if repo is None:
        return False
    try:
        return bool(ctx.services.forge.pipeline_address(repo.name, url))
    except Exception:
        return False


def _vouched_pull(ctx: Context, url: str) -> bool:
    """Whether the address is the lane's forge's own for a pull request of the project. A local lane's is not."""
    repo = getattr(ctx.lane, "repo", None)
    if repo is None:
        return False
    try:
        return bool(ctx.services.forge.pull_address(repo.name, url))
    except Exception:
        return False
