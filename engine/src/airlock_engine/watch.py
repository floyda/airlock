"""Following a run as it happens. It reads the ledger and the running worker's trajectory, and writes nothing.

It never reads a scorecard: of the hidden tests it shows the verdict count and no more. A trajectory is what a worker
printed, so every piece of text taken from one is cut to a short single line with its control characters removed.

The shape of a line tells where it came from. A line from the ledger has the time, then two spaces (columns 8 and 9
are blank). A line from a trajectory has the time, a space and ">" (column 9 is ">"); a line the viewer itself adds
about what it left out has "~" there. No ledger line has anything but a space in column 9, so what a worker prints,
which always comes after its marker, cannot look like a line of the engine's. Text from the ledger is also cut to one
printable line: 80 characters, or 200 for a fault's detail, a refusal's reason and a result's reason.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path

from . import unfinished
from .ledger import Event, Ledger
from .summary import clock

REPO = "/sandbox/repo/"
SHOWN = ("command", "file_path", "pattern", "path", "url", "description")   # the input worth showing, in this order
BLANK = " " * 8
MAX_LINE = 1 << 20     # a trajectory line longer than this is not read
NAME = 24              # the longest tool name shown
LONG = 200             # the longest reason or detail shown
MAX_CHUNK = 1 << 20    # the most of a trajectory read in one poll
MAX_ACTIONS = 100      # the most trajectory lines shown in one poll; the rest are counted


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


def one_line(value: object, limit: int = 80) -> str:
    """Text from the ledger, as one plain capped line."""
    return _short(str(value), limit)


def _said(content: object) -> str:
    """The words of a tool's result, which is a string or a list of text blocks."""
    if isinstance(content, list):
        content = next((each.get("text") for each in content if isinstance(each, dict)), "")
    return content if isinstance(content, str) else ""


@dataclass(frozen=True)
class Action:
    """One thing the worker did, already plain: its time as the trajectory gave it (or None), a short tool name
    (or `says` or `failed`), and one capped line of what it was given or said."""
    at: str | None
    tool: str
    text: str


def action(obj: dict) -> Action | None:
    """One thing the worker did, from one object of its trajectory. None for what is not shown."""
    message = obj.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list) or not content or not isinstance(content[0], dict):
        return None
    block, at = content[0], obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else None
    if obj.get("type") == "assistant" and block.get("type") == "tool_use" and isinstance(block.get("name"), str):
        given = block.get("input") if isinstance(block.get("input"), dict) else {}
        shown = next((given[key] for key in SHOWN if isinstance(given.get(key), str)), "")
        if shown.startswith(REPO):
            shown = shown[len(REPO):]
        return Action(at, _short(block["name"], NAME).lower(), _short(shown))
    if obj.get("type") == "assistant" and block.get("type") == "text" and isinstance(block.get("text"), str):
        return Action(at, "says", _short(block["text"]))
    if obj.get("type") == "user" and block.get("type") == "tool_result" and block.get("is_error") is True:
        return Action(at, "failed", _short(_said(block.get("content"))))
    return None


SAID = 2000     # the most kept of what the worker says or thinks, for the replay page and the dashboard
INPUT = 400     # the most kept of a tool call's main input, or of a failed call's words
EDITS = ("read", "edit", "multiedit", "write", "notebookedit")


def _cut(text: object, limit: int) -> str:
    """The text whole when it fits, else cut at a word before the limit with an ellipsis. Lines are kept."""
    text = text.strip() if isinstance(text, str) else ""
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    space = max(cut.rfind(" "), cut.rfind("\n"))
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip() + "…"


def _main_input(name: str, given: dict) -> str:
    """A tool call's main input, as the page shows it: the command, the path, the pattern, or the plan's items."""
    if name == "bash":
        shown = given.get("command")
    elif name in EDITS:
        shown = given.get("file_path") or given.get("notebook_path")
    elif name in ("grep", "glob"):
        shown = given.get("pattern")
    elif name == "todowrite":
        todos = given.get("todos") if isinstance(given.get("todos"), list) else []
        shown = "\n".join(f"{n}. {each['content']}" for n, each in
                          enumerate((each for each in todos if isinstance(each, dict)
                                     and isinstance(each.get("content"), str)), 1))
    else:
        shown = next((given[key] for key in SHOWN if isinstance(given.get(key), str)), "")
    shown = shown if isinstance(shown, str) else ""
    if shown.startswith(REPO):
        shown = shown[len(REPO):]
    return _cut(shown, INPUT)


def _lines(content: object) -> int:
    """How many lines a tool's result printed: its text blocks counted, never kept."""
    if isinstance(content, list):
        content = "".join(each.get("text") for each in content if isinstance(each, dict)
                          and isinstance(each.get("text"), str))
    if not isinstance(content, str) or not content:
        return 0
    return content.count("\n") + (0 if content.endswith("\n") else 1)


def actions(obj: dict) -> list[Action]:
    """Everything the worker did in one object of its trajectory, every block of it, as the replay page and the live
    dashboard show it: a tool call with its main input; `says` and `thinks` (empty when its thinking was not
    recorded) with their lines kept; `failed` with a failed call's words; and `done` for a call that worked, which
    says only "ok" and how many lines it printed, never what. Text is cut here and made plain by view.py.
    action() and action_line() are the terminal's reading, and stay as they are."""
    message = obj.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    at = obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else None
    made: list[Action] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if obj.get("type") == "assistant":
            if kind == "tool_use" and isinstance(block.get("name"), str):
                name = _short(block["name"], NAME).lower()
                given = block.get("input") if isinstance(block.get("input"), dict) else {}
                made.append(Action(at, name, _main_input(name, given)))
            elif kind == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                made.append(Action(at, "says", _cut(block["text"], SAID)))
            elif kind == "thinking":
                made.append(Action(at, "thinks", _cut(block.get("thinking"), SAID)))
        elif obj.get("type") == "user" and kind == "tool_result":
            if block.get("is_error") is True:
                made.append(Action(at, "failed", _cut(_said(block.get("content")), INPUT)))
            else:
                count = _lines(block.get("content"))
                made.append(Action(at, "done", f"ok, {count} line{'' if count == 1 else 's'}"))
    return made


def action_line(obj: dict, zone: tzinfo | None = None) -> str | None:
    """One thing the worker did, as a line of the live view. None for what is not shown."""
    made = action(obj)
    if made is None:
        return None
    at = _time(made.at, zone) if made.at else BLANK
    if made.tool == "says":
        return f"{at} > says   {made.text}"
    return f"{at} > {made.tool:<6} {made.text}".rstrip()


def _where(body: dict) -> str:
    stage = one_line(body.get("stage"))
    return f"iteration {one_line(body['iteration'], 12)}  {stage}" if body.get("iteration") else stage


def _finished(body: dict) -> str:
    output = body.get("output") or {}
    if body.get("signal") is None:
        return (f"{_where(body)}  cut short ({one_line(body.get('ended_by'), 12)})  {clock(body.get('duration_s') or 0)}"
                f"  ${body.get('cost_usd') or 0:.2f}")
    text = f"{_where(body)}  {one_line(body.get('signal'))}  {clock(body.get('duration_s') or 0)}"
    if output.get("turns") is not None:
        text += f"  {one_line(output['turns'], 12)} turns  ${body.get('cost_usd') or 0:.2f}"
    if body.get("stage") == "collect" and output.get("pushed"):
        text += f"  {one_line(output.get('after'))[:7]}"
    if "verdicts" in output:
        met = sum(1 for each in output["verdicts"] if each.get("verdict") == "met")
        text += f"  {met} of {len(output['verdicts'])} met"
    if output.get("url"):
        text += f"  {one_line(output['url'], LONG)}"
    return text


def event_line(event: Event, zone: tzinfo | None = None) -> str | None:
    """The line for a ledger event. None for one that is not shown."""
    body, at = event.body, _time(event.at, zone)
    if event.kind == "run_started":
        rounded = f", round {one_line(body['round'], 12)}" if body.get("round") else ""
        return f"{at}  run {'resumed' if body.get('resumed') else 'started'}: ticket {one_line(body.get('ticket'))}, lane {one_line(body.get('lane'))}{rounded}"
    if event.kind == "limit_near":
        left = body.get("cases_left")
        if body.get("raised"):
            return (f"{at}    ${body.get('spent_usd') or 0:.2f} spent of the ${body.get('limit_usd') or 0:.2f} expected"
                    + (f", {one_line(left, 12)} cases still to agree" if left is not None else "")
                    + f"; it goes on, up to ${body.get('most_usd') or 0:.2f}")
        return (f"{at}    near its limit: ${body.get('spent_usd') or 0:.2f} of ${body.get('limit_usd') or 0:.2f} spent"
                + (f", {one_line(left, 12)} cases still to agree" if left is not None else "")
                + f"; airlock allow RUN --usd N allows more, up to ${body.get('most_usd') or 0:.2f}")
    if event.kind == "burn_rate":
        return (f"{at}    all lanes together spend ${body.get('usd_per_hour') or 0:.2f} an hour, over your "
                f"${body.get('limit_usd_per_hour') or 0:.2f}; nothing is stopped for it")
    if event.kind == unfinished.EVENT:
        return f"{at}    {unfinished.line(body)}"
    if event.kind == "allowed" and body.get("by") == "auto_raise":
        return None   # said by the line that it came near its limit
    if event.kind == "cap_raised":
        return (f"{at}    the {one_line(body.get('stage'), 24)} stage came near its ${body.get('from_usd') or 0:.2f} and goes on, up to "
                f"${body.get('usd') or 0:.2f}")
    if event.kind == "allowed":
        return f"{at}  the owner allowed the run ${body.get('usd') or 0:.2f} in all"
    if event.kind == "feedback" and body.get("carried_on"):
        return f"{at}  carried on with a new limit: round {one_line(body.get('round'), 12)}"
    if event.kind == "feedback":
        return f"{at}  feedback given: round {one_line(body.get('round'), 12)}"
    if event.kind == "stage_started":
        mode = f" ({one_line(body['mode'])})" if body.get("mode") else ""
        return f"{at}  {_where(body)}{mode}  started"
    if event.kind == "sandbox_started":
        return f"{at}    sandbox {one_line(body.get('name'))} ({one_line(body.get('role'))})"
    if event.kind == "stage_finished":
        return f"{at}  {_finished(body)}"
    if event.kind == "fault":
        return f"{at}    fault in {one_line(body.get('stage'))}: {one_line(body.get('kind'))}: {one_line(body.get('detail'), LONG)}; {one_line(body.get('response'))}"
    if event.kind == "repo_refused":
        return f"{at}    repo refused: {one_line(body.get('reason'), LONG)}"
    if event.kind == "session_close_failed":
        return f"{at}    worker sandbox did not close cleanly ({one_line(body.get('error'))})"
    if event.kind == "swept":
        left = body.get("deleted") if isinstance(body.get("deleted"), list) else []
        said = ", ".join(one_line(name) for name in left[:10]) or "nothing"
        return f"{at}    swept stray sandboxes: {said}" + (f" ({one_line(body['list_failed'])})" if body.get("list_failed") else "")
    if event.kind == "graph_result":
        return f"{at}  result: {one_line(body.get('result'))}" + (f": {one_line(body['reason'], LONG)}" if body.get("reason") else "")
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
        self._behind = False                  # the trajectory has more than a poll may read
        self._closed = False                  # the latest event is the run's close
        self._primed = False                  # the latest event has been looked at, for a viewer started past it
        self._room = 0                        # bytes this poll may still read
        self._left = 0                        # trajectory lines this poll may still show
        self._unshown = 0                     # trajectory lines this poll left out

    @property
    def done(self) -> bool:
        """The run has closed, and nothing of its trajectory is left unread."""
        return self._closed and not self._behind

    def _actions(self) -> list[str]:
        if self._trajectory is None:
            return []
        try:
            with open(self._trajectory, "rb") as file:
                size = os.fstat(file.fileno()).st_size
                if size < self._offset:       # a different, shorter file: start again
                    self._offset, self._partial, self._skipping = 0, b"", False
                file.seek(self._offset)
                data = file.read(max(self._room, 0))
        except OSError:
            return []
        self._room -= len(data)
        self._offset += len(data)
        self._behind = self._offset < size
        *whole, partial = (self._partial + data).split(b"\n")
        if self.done:                         # nothing more is coming: a last line without its newline is whole
            whole, partial = [*whole, partial], b""
        found: list[str] = []
        for raw in whole:
            skipped, self._skipping = self._skipping or len(raw) > MAX_LINE, False
            if skipped:
                continue
            try:
                obj = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            line = action_line(obj, self._zone) if isinstance(obj, dict) else None
            if line is None:
                continue
            if self._left > 0:
                self._left -= 1
                found.append(line)
            else:
                self._unshown += 1
        if self._skipping or len(partial) > MAX_LINE:
            partial, self._skipping = b"", True
        self._partial = partial
        return found

    def _flush(self) -> list[str]:
        """The worker's new actions, and a line saying how many were left out."""
        found = self._actions()
        if self._unshown:
            found.append(f"{BLANK} ~ ... {self._unshown} more")
            self._unshown = 0
        return found

    def _left_behind(self) -> list[str]:
        """A note, if the viewer is leaving a trajectory it did not read to its end."""
        if self._trajectory is None:
            return []
        try:
            size = self._trajectory.stat().st_size
        except OSError:
            return []
        unread = max(size - self._offset, 0) + len(self._partial)
        if not unread:
            return []
        return [f"{BLANK} ~ {one_line(self._trajectory.name)}: {unread} bytes not read, its remaining actions are not shown"]

    def _prime(self) -> None:
        """A viewer started past the run's close has no new event to tell it the run is over: look at the latest."""
        last = self._ledger.next_seq(self._run_id) - 1
        if last > 0:
            self._closed = self._ledger.events(self._run_id, after=last - 1)[-1].kind == "run_closed"
        self._primed = True

    def poll(self) -> list[str]:
        lines: list[str] = []
        self._room, self._left, self._unshown = MAX_CHUNK, MAX_ACTIONS, 0
        try:
            events = self._ledger.events(self._run_id, after=self._after)
            if not events and not self._primed:
                self._prime()
        except sqlite3.OperationalError:
            events = []                       # the ledger is busy or not there yet: try again next time
        self._primed = self._primed or bool(events)
        for event in events:
            self._after = event.seq
            lines += self._flush()            # what the worker did before this event comes first
            self._closed = event.kind == "run_closed"
            if event.kind == "stage_started":
                lines += self._left_behind()
                named = event.body.get("trajectory")
                self._trajectory, self._offset, self._partial, self._skipping, self._behind = (
                    self._folder / named if isinstance(named, str) else None), 0, b"", False, False
            line = event_line(event, self._zone)
            if line is not None:
                lines.append(line)
        return lines + self._flush()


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
