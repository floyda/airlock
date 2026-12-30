"""A person's verdict on a criterion only a person can judge (`by_person` in the manifest), kept in the ledger:
`airlock judged --lane NAME AC-24 met|not_met "<one line>"`. It runs nothing and calls no model. Reports then say
where each such criterion stands, and when the base branch has moved past the commit it was judged on. A verdict
never reaches a worker and never stops a run. It counts for its own lane only, unless whoever records it names other
lanes that build the same repository (airlock-lab design note 2026-12-18-airlock-person-verdicts-design.md)."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from datetime import datetime

from . import gitio, lanes, tickets
from .crossing import NAME
from .ledger import Event, Ledger, broken

TICKET = "verdict"         # the runs `airlock judged` records, named verdict-N
EVENT = "person_verdict"
VERDICTS = ("met", "not_met")
LINE_MAX = 300             # the most characters a verdict's line may be
COMMIT = re.compile(r"[0-9a-f]{7,64}")


class Refused(Exception):
    """A verdict that cannot be recorded, in fixed words."""


def _line(text: str) -> str:
    """The owner's words, held to one plain line."""
    said = " ".join(text.split())
    if not said:
        raise Refused("say in one line what the verdict rests on")
    if len(said) > LINE_MAX:
        raise Refused(f"the line is over {LINE_MAX} characters")
    if any(unicodedata.category(char) in ("Cc", "Cf") for char in said):
        raise Refused("the line holds a control character")
    return said


def _identity() -> str | None:
    """The git identity of whoever records the verdict, as git would sign a commit with it."""
    try:
        name = gitio.git("config", "--get", "user.name").strip()
    except Exception:
        return None
    return name[:80] or None


def record(config: lanes.Config, name: str, criterion: str, verdict: str, line: str, *,
           commit: str | None = None, also: Sequence[str] = (), forges: Callable[[lanes.Repo], object] | None = None,
           identity: Callable[[], str | None] = _identity) -> str:
    """Keep one verdict as a run of its own, verdict-N, and one more on each lane in `also`, which says the lane it was
    first given on. Refused unless the criterion is by_person on each of them, and nothing is then kept. Returns the
    first run's id."""
    from . import control, forge
    if name not in config.lanes:
        raise Refused(f"there is no ticket lane {name}")
    lane = config.lanes[name]
    if verdict not in VERDICTS:
        raise Refused("a verdict is met or not_met")
    others = [each for each in dict.fromkeys(also) if each != name]
    for other in others:
        if other not in config.lanes:
            raise Refused("--also-lane names no ticket lane of this lane file; nothing was recorded")
        if _repository(config.lanes[other]) != _repository(lane):
            raise Refused("--also-lane names a lane that builds another repository; nothing was recorded")
    for each in (name, *others):
        _by_person(config.lanes[each], criterion, "" if each == name else f" of lane {each}")
    said = _line(line)
    if commit is None:
        try:
            commit = (forges or forge.for_repo)(lane.repo).branch_tip(lane.repo.name, lane.repo.base)
        except Exception:
            commit = None
        if commit is None:
            raise Refused(f"the tip of {lane.repo.base} could not be read; name the commit with --commit")
    if not COMMIT.fullmatch(commit):
        raise Refused("a commit is named by its hexadecimal id")
    home = control.made_home(config)
    if (changed := broken(home / "ledger.db")) is not None:
        raise Refused(changed)
    ledger = Ledger(home / "ledger.db")
    try:
        who, kept = identity(), []
        for each in (name, *others):
            run_id = ledger.new_run(TICKET, each, "sha256:" + "0" * 64)
            ledger.add(run_id, "run_started", {"ticket": TICKET, "lane": each, "resumed": False, "verdict": True})
            ledger.add(run_id, EVENT, {"criterion": criterion, "verdict": verdict, "line": said, "commit": commit,
                                       "by": who, **({"given_on": name} if others else {})})
            ledger.add(run_id, "graph_result", {"result": "passed", "reason": "", "stopped_at": None, "code": ""})
            ledger.add(run_id, "run_closed", {})
            kept.append(run_id)
    finally:
        ledger.close()
    return kept[0]


def _repository(lane: lanes.Lane) -> tuple:
    return lane.repo.forge, lane.repo.host, lane.repo.name


def _by_person(lane: lanes.Lane, criterion: str, whose: str) -> None:
    """Refuses a criterion the lane's hidden tests judge."""
    try:
        stand = tickets.standing(lane.holdouts)
    except tickets.TicketError:
        raise Refused(f"the hidden tests' manifest{whose} cannot be read") from None
    if not NAME.fullmatch(criterion) or criterion not in stand.by_person:
        raise Refused(f"{criterion if NAME.fullmatch(criterion) else 'that'} is not listed under by_person in the "
                      f"hidden tests' manifest{whose}: every other criterion is judged by hidden tests")


def latest(ledger: Ledger | None, name: str) -> dict[str, tuple[Event, dict]]:
    """Each criterion's latest verdict on the lane: its event, for the time, and its body."""
    found: dict[str, tuple[Event, dict]] = {}
    if ledger is None:
        return found
    for run in ledger.runs():
        if run.lane != name or run.ticket != TICKET:
            continue
        for event in ledger.events(run.run_id):
            body = event.body
            if event.kind == EVENT and isinstance(body.get("criterion"), str) and body.get("verdict") in VERDICTS:
                found[body["criterion"]] = (event, body)
    return found


def _when(at: str) -> str:
    try:
        when = datetime.fromisoformat(at)
        return f"{when.day} {when:%b}"
    except ValueError:
        return "?"


def lines(config: lanes.Config, ledger: Ledger | None, name: str,
          forges: Callable[[lanes.Repo], object] | None = None) -> list[str]:
    """One line for each by_person criterion of the lane: its latest verdict, whether the base branch has moved past
    the commit it was judged on, or that it was never judged. The base's tip is asked once, when `forges` is given."""
    lane = config.lanes.get(name)
    if lane is None:
        return []
    try:
        stand = tickets.standing(lane.holdouts)
        listed = [each for each in stand.criteria if each in stand.by_person]
    except tickets.TicketError:
        return []
    kept = latest(ledger, name)
    tip = None
    if forges is not None and kept:
        try:
            tip = forges(lane.repo).branch_tip(lane.repo.name, lane.repo.base)
        except Exception:
            tip = None   # a report never waits on, or fails for, the forge
    said: list[str] = []
    for criterion in listed:
        if criterion not in kept:
            said.append(f"{criterion}: never judged")
            continue
        event, body = kept[criterion]
        commit = str(body.get("commit"))[:7]
        word = "met" if body["verdict"] == "met" else "NOT MET"
        given = body.get("given_on")
        first = f", first given on lane {given}" if isinstance(given, str) and given != name else ""
        if isinstance(tip, str) and tip != body.get("commit"):
            said.append(f"{criterion}: {word} on {commit}{first}; {lane.repo.base} has moved since; judge it again")
            continue
        who = body.get("by") if isinstance(body.get("by"), str) else "?"
        said.append(f'{criterion}: {word} ({who}, {_when(event.at)}, on {commit}{first}): "{body.get("line")}"')
    return said


def is_verdict_run(events: list[Event]) -> bool:
    return any(event.kind == "run_started" and event.body.get("verdict") is True for event in events)
