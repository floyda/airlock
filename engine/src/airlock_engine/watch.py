"""Following a run as it happens. It reads the ledger and the running worker's trajectory, and writes nothing.

It never reads a scorecard: of the hidden tests it shows the verdict count and no more. A trajectory is what a worker
printed, so every piece of text taken from one is cut to a short single line with its control characters removed.
"""
from __future__ import annotations

import json
import sqlite3
import time
import unicodedata
from collections.abc import Callable
from datetime import datetime, tzinfo
from pathlib import Path

from .ledger import Event, Ledger
from .summary import clock

REPO = "/sandbox/repo/"
SHOWN = ("command", "file_path", "pattern", "path", "url", "description")   # the input worth showing, in this order
BLANK = " " * 8
MAX_LINE = 1 << 20     # a trajectory line longer than this is not read
NAME = 24              # the longest tool name shown


def _time(stamp: object, zone: tzinfo | None) -> str:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone(zone).strftime("%H:%M:%S")
    except ValueError:
        return BLANK


def _plain(text: str) -> str:
    """The text with each control, format, separator or unassigned character made a space or dropped."""
    return "".join(" " if unicodedata.category(char) in ("Cc", "Zl", "Zp") else char for char in text
                   if unicodedata.category(char) not in ("Cf", "Cs", "Co", "Cn"))


def _short(text: str, limit: int = 80) -> str:
    """The first line of the text, plain, and cut to the limit."""
    lines = text.strip().splitlines()
    first = _plain(lines[0][:limit * 4]) if lines else ""
    return first if len(first) <= limit else first[:limit - 3] + "..."


def _said(content: object) -> str:
    """The words of a tool's result, which is a string or a list of text blocks."""
    if isinstance(content, list):
        content = next((each.get("text") for each in content if isinstance(each, dict)), "")
    return content if isinstance(content, str) else ""


def action_line(obj: dict, zone: tzinfo | None = None) -> str | None:
    """One thing the worker did, from one object of its trajectory. None for what is not shown."""
    message = obj.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list) or not content or not isinstance(content[0], dict):
        return None
    block, at = content[0], _time(obj.get("timestamp"), zone) if obj.get("timestamp") else BLANK
    if obj.get("type") == "assistant" and block.get("type") == "tool_use" and isinstance(block.get("name"), str):
        given = block.get("input") if isinstance(block.get("input"), dict) else {}
        shown = next((given[key] for key in SHOWN if isinstance(given.get(key), str)), "")
        if shown.startswith(REPO):
            shown = shown[len(REPO):]
        return f"{at}    {_short(block['name'], NAME).lower():<6} {_short(shown)}".rstrip()
    if obj.get("type") == "assistant" and block.get("type") == "text" and isinstance(block.get("text"), str):
        return f"{at}    says   {_short(block['text'])}"
    if obj.get("type") == "user" and block.get("type") == "tool_result" and block.get("is_error") is True:
        return f"{at}    failed {_short(_said(block.get('content')))}".rstrip()
    return None


def _where(body: dict) -> str:
    stage = body.get("stage")
    return f"iteration {body['iteration']}  {stage}" if body.get("iteration") else f"{stage}"


def _finished(body: dict) -> str:
    output = body.get("output") or {}
    text = f"{_where(body)}  {body.get('signal')}  {clock(body.get('duration_s') or 0)}"
    if output.get("turns") is not None:
        text += f"  {output['turns']} turns  ${body.get('cost_usd') or 0:.2f}"
    if body.get("stage") == "collect" and output.get("pushed"):
        text += f"  {str(output.get('after'))[:7]}"
    if "verdicts" in output:
        met = sum(1 for each in output["verdicts"] if each.get("verdict") == "met")
        text += f"  {met} of {len(output['verdicts'])} met"
    if output.get("url"):
        text += f"  {output['url']}"
    return text


def event_line(event: Event, zone: tzinfo | None = None) -> str | None:
    """The line for a ledger event. None for one that is not shown."""
    body, at = event.body, _time(event.at, zone)
    if event.kind == "run_started":
        return f"{at}  run {'resumed' if body.get('resumed') else 'started'}: ticket {body.get('ticket')}, lane {body.get('lane')}"
    if event.kind == "stage_started":
        mode = f" ({body['mode']})" if body.get("mode") else ""
        return f"{at}  {_where(body)}{mode}  started"
    if event.kind == "sandbox_started":
        return f"{at}    sandbox {body.get('name')} ({body.get('role')})"
    if event.kind == "stage_finished":
        return f"{at}  {_finished(body)}"
    if event.kind == "fault":
        return f"{at}    fault in {body.get('stage')}: {_plain(str(body.get('kind')))}: {_plain(str(body.get('detail')))}; {body.get('response')}"
    if event.kind == "repo_refused":
        return f"{at}    repo refused: {_plain(str(body.get('reason')))}"
    if event.kind == "session_close_failed":
        return f"{at}    worker sandbox did not close cleanly ({_plain(str(body.get('error')))})"
    if event.kind == "graph_result":
        return f"{at}  result: {body.get('result')}" + (f": {body['reason']}" if body.get("reason") else "")
    return None


class Follower:
    """Gives, each time it is asked, the lines that are new: stage lines, and the running worker's actions."""

    def __init__(self, ledger: Ledger, run_id: str, folder: Path, *, zone: tzinfo | None = None, after: int = 0) -> None:
        self._ledger, self._run_id, self._folder, self._zone = ledger, run_id, folder, zone
        self._after = after                   # the last event seen
        self._trajectory: Path | None = None  # the trajectory being followed
        self._offset = 0                      # how far into it
        self._partial = b""                   # a last line not yet finished
        self._skipping = False                # in a line too long to read, up to its end
        self.done = False

    def _actions(self) -> list[str]:
        if self._trajectory is None:
            return []
        try:
            with open(self._trajectory, "rb") as file:
                file.seek(self._offset)
                data = file.read()
        except OSError:
            return []
        self._offset += len(data)
        *whole, partial = (self._partial + data).split(b"\n")
        found: list[str] = []
        for raw in whole:
            skipped, self._skipping = self._skipping or len(raw) > MAX_LINE, False
            if skipped:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            line = action_line(obj, self._zone) if isinstance(obj, dict) else None
            if line is not None:
                found.append(line)
        if self._skipping or len(partial) > MAX_LINE:
            partial, self._skipping = b"", True
        self._partial = partial
        return found

    def poll(self) -> list[str]:
        lines: list[str] = []
        try:
            events = self._ledger.events(self._run_id, after=self._after)
        except sqlite3.OperationalError:
            events = []                       # the ledger is busy or not there yet: try again next time
        for event in events:
            self._after = event.seq
            lines += self._actions()          # what the worker did before this event comes first
            if event.kind == "stage_started":
                named = event.body.get("trajectory")
                self._trajectory, self._offset, self._partial, self._skipping = (
                    self._folder / named if isinstance(named, str) else None), 0, b"", False
            if event.kind == "run_closed":
                self.done = True
            line = event_line(event, self._zone)
            if line is not None:
                lines.append(line)
        return lines + self._actions()


def follow(ledger: Ledger, run_id: str, folder: Path, write: Callable[[str], None], *,
           stop: Callable[[], bool] = lambda: False, pause: float = 0.5, sleep: Callable[[float], None] = time.sleep,
           zone: tzinfo | None = None, after: int = 0) -> None:
    """Write the run's lines as they come, until it closes or stop() says so."""
    follower = Follower(ledger, run_id, folder, zone=zone, after=after)
    while True:
        halt = stop()
        for line in follower.poll():
            write(line)
        if follower.done or halt:
            return
        sleep(pause)
