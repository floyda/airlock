"""Lessons: the owner's short advice on how to work on a project, which every later ticket worker of a lane is given,
and what the host counts to suggest more (airlock-lab design note 2026-12-21-airlock-lessons-design.md).

The lessons file is the owner's own, on the host. It is text that crosses, so it is held to the rules of feedback, and
to guards against hidden-test detail: a refusal says which kind in fixed words and never quotes what matched. A run
keeps its own copy, so that every worker of the run is told the same.

What to suggest is counted from the ledger with no model: what has happened on two or more tickets of the lane. A
model then drafts (stages/draft_lessons.py), and only the owner adopts: nothing here writes to the lessons file."""
from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from . import crossing, lanes, tickets, words
from .ledger import Event, Ledger

QUOTE = 40                      # this many characters in a row that a hidden-test file also holds are a quotation
COPY = "lessons.md"             # the run's own copy, in its folder
SUGGESTED = "lessons-suggested.md"   # beside the ledger: the drafts that wait for the owner
SUGGESTED_BYTES = 8 * 1024      # the most that file holds: the oldest drafts go first
STAGE = "draft_lessons"

NAMES_CRITERION = "it names a criterion of the hidden tests"
NAMES_SCENARIO = "it names a scenario file of the hidden tests"
QUOTES_TEST = f"it holds {QUOTE} or more characters in a row that are also in a hidden-test file"
NOT_CHECKED = "the hidden tests could not be read through to check it against them"


class Refused(ValueError):
    """The lessons may not cross. The message is fixed words, never the file's text."""


def read(path: Path) -> str | None:
    """The lessons as they may cross, or None when the file is missing or holds nothing but white space. Only a
    regular file is opened, and never more of it than the limit and one byte is read."""
    try:
        # Not blocking: a pipe is not waited on, and is refused by the look after it is opened.
        handle = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused(f"it cannot be read ({type(exc).__name__})") from None
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise Refused("it is not a regular file")
        data = b""
        while len(data) <= crossing.MAX_LESSONS_BYTES:
            more = os.read(handle, crossing.MAX_LESSONS_BYTES + 1 - len(data))
            if not more:
                break
            data += more
    except OSError as exc:
        raise Refused(f"it cannot be read ({type(exc).__name__})") from None
    finally:
        os.close(handle)
    try:
        return crossing.lessons_text(data)
    except ValueError as exc:
        raise Refused(str(exc)) from None


def _squeezed(text: str) -> str:
    """One space for any run of white space, and no regard to letter case."""
    return " ".join(text.split()).casefold()


def _quotes(needle: str, text: str) -> bool:
    """Whether QUOTE characters in a row of needle are in text. Any such stretch holds a whole block of half that
    length, counted from needle's start, so only those are searched for and each find is widened."""
    half = QUOTE // 2
    for start in range(0, len(needle) - half + 1, half):
        block = needle[start:start + half]
        at = text.find(block)
        while at != -1:
            left = 0
            while left < half and left < start and left < at and needle[start - left - 1] == text[at - left - 1]:
                left += 1
            end = half
            while (end + left < QUOTE and start + end < len(needle) and at + end < len(text)
                   and needle[start + end] == text[at + end]):
                end += 1
            if left + end >= QUOTE:
                return True
            at = text.find(block, at + 1)
    return False


def _raise(exc: OSError) -> None:
    raise exc


def hidden_detail(text: str, holdouts: Path) -> str | None:
    """Which kind of hidden-test detail the text holds, in fixed words, or None. A scenario file's name counts with
    its ending anywhere, and without it as a whole word unless it is one plain word, which any advice may use."""
    try:
        if words.Matcher((), sorted(tickets.criteria(holdouts))).first(text) is not None:
            return NAMES_CRITERION
        folded, needle, quoted = text.casefold(), _squeezed(text), False
        for top, folders, files in os.walk(holdouts, onerror=_raise):
            folders[:] = [name for name in folders if name.casefold() != ".git"]
            scenarios = "scenarios" in Path(top).relative_to(holdouts).parts
            for name in files:
                if name.casefold() == ".git":
                    continue
                if scenarios:
                    stem = name.rsplit(".", 1)[0]
                    telling = not stem.isalpha() and len(stem) > 1
                    if name.casefold() in folded or (telling and words.Matcher((), [stem]).first(text) is not None):
                        return NAMES_SCENARIO
                path = Path(top) / name
                if not quoted and len(needle) >= QUOTE and path.is_file():
                    quoted = _quotes(needle, _squeezed(path.read_bytes().decode("utf-8", "replace")))
    except (OSError, tickets.TicketError):
        return NOT_CHECKED
    return QUOTES_TEST if quoted else None


def problem(lane: lanes.Lane) -> str | None:
    """Why the lane's lessons file may not cross as it is now, or None: the file's name and fixed words."""
    try:
        text = read(lane.lessons.file)
    except Refused as exc:
        why: str | None = str(exc)
    else:
        why = hidden_detail(text, lane.holdouts) if text is not None else None
    return f"the lessons file {lane.lessons.file} cannot be used: {why}" if why is not None else None


def text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def kept(folder: Path, wanted: str | None) -> str:
    """The run's own copy of the lessons, "" when it was given none. Raises Refused when the copy is not what the
    run recorded: such a text is never handed to a worker."""
    if wanted is None:
        return ""
    try:
        text = (folder / COPY).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        text = None
    if text is None or text_hash(text) != wanted:
        raise Refused(f"{COPY} in the run's folder is not the lessons the run was given; put it back, or run the "
                      "ticket again")
    return text


# What is counted. A fault is one a worker's way of working can cause: not a login, the forge or the network.
FAULTS = frozenset({"worker_crashed", "worker_lost", "over_budget", "budget_spent", "secret_in_repo"})
KINDS = {
    "ci_step": "the project's own CI failed at the same step",
    "refused_word": "a commit was refused for the same word",
    "refused_path": "a commit was refused for changing the same protected path",
    "refused_ci": "a commit was refused for changing the project's CI configuration",
    "first_build": "the first attempt did not build",
    "fault": "an attempt was ended by the same fault",
    "feedback": "the owner gave the same feedback",
    "review": "the reviewer sent back the same kind of finding, and the worker did not dispute it",
}
NOT_TICKETS = frozenset({"judge", "stubs", "verdict"})   # what a lane's runs with no worker are named after
MAX_REPEATS = 10       # the most repeats one draft is given; the rest wait for the next
MAX_RUNS = 5           # the most runs of one repeat whose words are handed over, the newest


@dataclass(frozen=True)
class Repeat:
    """Something that has happened on two or more tickets of a lane."""
    kind: str
    what: str                             # the step, word, path, fault or feedback; "" when the kind says it all
    runs: tuple[tuple[str, str], ...]     # each run it happened in, oldest first: (ticket, run id)

    @property
    def ident(self) -> str:
        """Names the repeat in the ledger, which does not hold `what`."""
        return hashlib.sha256(f"{self.kind}\0{_squeezed(self.what)}".encode()).hexdigest()[:16]

    @property
    def tickets(self) -> list[str]:
        return sorted({ticket for ticket, _ in self.runs})


def feedback_given(events: list[Event], folder: Path) -> list[tuple[int, str]]:
    """Each round's feedback on a run as it was kept in the run's folder; one that is gone or changed is left out."""
    found = []
    for event in events:
        if event.kind != "feedback":
            continue
        try:
            data = (folder / Path(str(event.body.get("file"))).name).read_bytes()
        except OSError:
            continue
        if "sha256:" + hashlib.sha256(data).hexdigest() == event.body.get("hash"):
            found.append((event.body.get("round"), data.decode("utf-8", "replace")))
    return found


def _happened(events: list[Event], folder: Path) -> dict[tuple[str, str], str]:
    """What one run shows of what is counted: (kind, what with white space and case set aside) -> what."""
    found: dict[tuple[str, str], str] = {}

    def saw(kind: str, what: object = "") -> None:
        if isinstance(what, str):
            found.setdefault((kind, _squeezed(what)), what)

    for event in events:
        body = event.body
        output = body.get("output") if isinstance(body.get("output"), dict) else {}
        where = (body.get("stage"), body.get("signal"))
        if event.kind == "stage_finished" and where == ("pipeline", "failed"):
            for job in output.get("jobs") if isinstance(output.get("jobs"), list) else []:
                if isinstance(job, dict) and isinstance(job.get("name"), str):
                    step = job.get("step")
                    saw("ci_step", f"{job['name']}: {step}" if isinstance(step, str) else job["name"])
        elif event.kind == "stage_finished" and where == ("collect", "no_commit"):
            if output.get("refused") == "words" and output.get("word") is not None:
                saw("refused_word", output["word"])
            elif output.get("refused") == "protected":
                saw("refused_path", output.get("path"))
            elif output.get("refused") == "workflows":
                saw("refused_ci")
        elif event.kind == "stage_finished" and where == ("validate", "build_failed") and body.get("iteration") == 1:
            saw("first_build")
        elif (event.kind == "fault" and body.get("kind") in FAULTS and body.get("allowance") != "heartbeat"
              and isinstance(body.get("iteration"), int) and body["iteration"] > 0):
            saw("fault", body["kind"])
    for _, text in feedback_given(events, folder):
        saw("feedback", text)
    from . import raised   # here: it goes by this module
    for label, file, _ in raised.kinds(events):
        saw("review", f"{label}: {file}")
    return found


def due(ledger: Ledger, lane: str, runs: Path) -> list[Repeat]:
    """What has happened on two or more tickets of the lane and has not been drafted for since its latest ticket, in
    the order it was first seen. `runs` is the folder of every run's folder. No model is asked."""
    seen: dict[tuple[str, str], list[tuple[str, str]]] = {}
    said: dict[tuple[str, str], str] = {}
    drafted: dict[str, set[str]] = {}
    for run in ledger.runs():
        if run.lane != lane or run.ticket in NOT_TICKETS:
            continue
        events = ledger.events(run.run_id)
        for key, what in _happened(events, runs / run.run_id).items():
            seen.setdefault(key, []).append((run.ticket, run.run_id))
            said.setdefault(key, what)
        for event in events:
            output = event.body.get("output")
            if (event.kind == "stage_finished" and event.body.get("stage") == STAGE and isinstance(output, dict)
                    and output.get("settled") is True):
                for each in output.get("repeats") or []:
                    drafted.setdefault(each["id"], set()).update(each["tickets"])
    found = [Repeat(key[0], said[key], tuple(where)) for key, where in seen.items()]
    return [each for each in found if len(each.tickets) > 1 and set(each.tickets) - drafted.get(each.ident, set())]


def crossed(events: list[Event], forge: str) -> list[tuple[int, str]]:
    """What a run's workers were told after each attempt, by the attempt's number, in the words they were given. An
    attempt no later worker followed told nobody anything, and is not here."""
    signals: dict[tuple[str, int], str] = {}
    outputs: dict[tuple[str, int], dict] = {}
    followed: set[int] = set()
    for event in events:
        body = event.body
        if event.kind == "stage_finished" and body.get("signal") is not None:
            key = (body["stage"], body["iteration"])
            signals[key], outputs[key] = body["signal"], body.get("output") or {}
        elif event.kind == "iteration_restarted":
            for key in [key for key in signals if key[1] == body.get("iteration")]:
                del signals[key], outputs[key]
        elif event.kind == "stage_started" and body.get("stage") == "implement":
            followed.add(body["iteration"] - 1)
    found = []
    for iteration in sorted(followed - {0}):
        try:
            told = crossing.from_run(signals, outputs, iteration, forge=forge)
        except Exception:
            continue   # a run from an older airlock whose record cannot be read: nothing of it is handed over
        if told is not None:
            found.append((iteration, crossing.told(told)))
    return found


# The drafts that wait for the owner.

HEAD = ("# Lessons airlock suggests\n\nA model drafted these from what keeps happening. Copy any you agree with into "
        "your lessons file, in your own words if you like, and delete here what you have dealt with. No worker is "
        "given this file.\n\n")
_SECTION = re.compile(r"(?m)^(?=## From )")


def _heading(run_id: str, lane: str) -> str:
    return f"## From {run_id}, lane {' '.join(lane.split())}"


def count(draft: str) -> int | None:
    """How many lessons a draft holds: each is one line beginning with `- `. None when it holds anything else."""
    lines = [line for line in draft.splitlines() if line.strip()]
    return len(lines) if all(line.startswith("- ") and line[2:].strip() for line in lines) else None


def suggest(home: Path, run_id: str, lane: str, draft: str) -> Path:
    """Add a draft to the suggestions, whole or not at all, dropping the oldest while the file would be over its
    limit. Every draft is also in its run's folder."""
    path = home / SUGGESTED
    try:
        before = path.read_text(encoding="utf-8", errors="replace").removeprefix(HEAD)
    except FileNotFoundError:
        before = ""
    parts = [part.rstrip("\n") + "\n\n" for part in _SECTION.split(before) if part.strip()]
    parts.append(f"{_heading(run_id, lane)}\n\n{draft.strip()}\n")
    while len(parts) > 1 and len((HEAD + "".join(parts)).encode()) > SUGGESTED_BYTES:
        parts.pop(0)
    made = path.with_name(f".{path.name}.{os.getpid()}")
    made.write_text(HEAD + "".join(parts), encoding="utf-8")
    os.replace(made, path)
    return path


def waiting(home: Path, lane: str) -> int:
    """How many suggested lessons of the lane the file still holds. Never raises."""
    try:
        with open(home / SUGGESTED, "rb") as file:
            text = file.read(4 * SUGGESTED_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return 0
    ours = f", lane {' '.join(lane.split())}"
    return sum(sum(1 for line in part.splitlines() if line.startswith("- ")) for part in _SECTION.split(text)
               if part.startswith("## From ") and re.fullmatch(r"## From \S+" + re.escape(ours), part.splitlines()[0]))
