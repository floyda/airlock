"""What leaves the host about a run, other than its pull request: every field is named here, and nothing is copied
through whole. A new field is a change to this module and its tests, as a new word to a worker is a change to
crossing.py. Of the hidden tests only what a worker already sees: counts of criteria and of failing checks.

Never here: a scorecard's content, a build log, a fault's detail, a stage's own reason, the worker's output or
summary, the ticket's body, the spec or the owner's feedback. The ledger's bodies are airlock's own and may change;
these fields are a promise, versioned by SCHEMA."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from .faults import RESPONSES
from .ledger import Event
from .summary import summarise

SCHEMA = 1   # added fields keep it; a changed meaning raises it
KINDS = ("run_started", "attempt", "run_ended", "run_refused", "agreement_handed_back")
TITLE = 120  # the most of a ticket's title that is sent

_COMMON = frozenset({"schema", "kind", "run_id", "seq", "at", "ticket", "lane", "round", "title"})
FIELDS: dict[str, frozenset[str]] = {
    "run_started": _COMMON | {"resumed"},
    "attempt": _COMMON | {"iteration", "outcome", "criteria_met", "criteria_total", "failing_all"},
    "run_ended": _COMMON | {"result", "reason", "stage", "signal", "fail", "pull_request", "pipeline", "iterations",
                            "rounds", "wall_s", "cost_usd"},
    # Before anything starts: no ledger event, so no seq and no round.
    "run_refused": (_COMMON - {"seq", "round"}) | {"command", "reason", "held_by", "problems"},
    # An agreement run's comparison did not agree: its counts only, never a case, an answer or the report's path.
    "agreement_handed_back": _COMMON | {"cases", "disagreed", "undecided"},
}

# A stage's finish that is an attempt, and what it is called.
_ATTEMPTS = {("filter", None): "tested", ("validate", "build_failed"): "build_failed",
             ("assemble", "build_failed"): "build_failed", ("collect", "no_commit"): "no_commit"}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


@dataclass(frozen=True)
class RunFacts:
    """What every notification of one run says about it."""
    run_id: str
    ticket: str
    lane: str
    title: str | None   # the ticket's title; None for a joint lane, which has no ticket


def plain_title(text: str | None) -> str | None:
    """A title made plain: no control or format characters, one space for any run of white space, at most TITLE."""
    if text is None:
        return None
    kept = "".join(" " if char.isspace() else char for char in text
                   if char.isspace() or not unicodedata.category(char).startswith("C"))
    return " ".join(kept.split())[:TITLE]


def _plain_name(value: object) -> str | None:
    """A name airlock or the lane file fixed (a stage, a signal, a fail node's reason), or None if it is not one."""
    return value if isinstance(value, str) and _NAME.fullmatch(value) else None


def _round(events: list[Event], seq: int) -> int:
    return 1 + sum(1 for event in events if event.kind == "feedback" and event.seq < seq)


def _common(kind: str, facts: RunFacts, event: Event, events: list[Event]) -> dict:
    return {"schema": SCHEMA, "kind": kind, "run_id": facts.run_id, "seq": event.seq, "at": event.at,
            "ticket": facts.ticket, "lane": facts.lane, "round": _round(events, event.seq),
            "title": plain_title(facts.title)}


def started(facts: RunFacts, event: Event, events: list[Event]) -> dict:
    """After the run_started event: a first start, a resume or a new round."""
    return {**_common("run_started", facts, event, events), "resumed": event.body.get("resumed") is True}


def attempt(facts: RunFacts, event: Event, events: list[Event]) -> dict | None:
    """After a stage_finished that is an attempt: tested, a build that failed, or no commit. None for any other."""
    body = event.body
    stage, signal = body.get("stage"), body.get("signal")
    if signal is None:
        return None
    outcome = _ATTEMPTS.get((stage, None) if stage == "filter" else (stage, signal))
    if outcome is None:
        return None
    met = total = failing = None
    if outcome == "tested":
        output = body.get("output") or {}
        verdicts = output.get("verdicts") if isinstance(output.get("verdicts"), list) else []
        met = sum(1 for each in verdicts if isinstance(each, dict) and each.get("verdict") == "met")
        total = len(verdicts)
        failing = output.get("failing_all") if isinstance(output.get("failing_all"), int) else None
    iteration = body.get("iteration")
    return {**_common("attempt", facts, event, events), "iteration": iteration if isinstance(iteration, int) else None,
            "outcome": outcome, "criteria_met": met, "criteria_total": total, "failing_all": failing}


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def handed_back(facts: RunFacts, event: Event, events: list[Event]) -> dict | None:
    """After an agreement run's compare stage, when its readers did not agree. None for any other stage_finished."""
    body = event.body
    if (body.get("stage"), body.get("signal")) != ("compare", "not_agreed"):
        return None
    output = body.get("output") if isinstance(body.get("output"), dict) else {}
    return {**_common("agreement_handed_back", facts, event, events), "cases": _whole(output.get("cases")),
            "disagreed": _whole(output.get("disagreed")), "undecided": _whole(output.get("undecided"))}


def _reason(body: dict) -> dict:
    """graph_result's fixed code as the notification's reason, with what goes beside it. Never its free text."""
    code = body.get("code")
    said = {"reason": "other", "stage": None, "signal": None, "fail": None}
    if code == "" or (isinstance(code, str) and code in RESPONSES):
        said["reason"] = code
    elif code == "stage_signal":
        said.update(reason=code, stage=_plain_name(body.get("stage")), signal=_plain_name(body.get("signal")))
    elif code == "graph":
        # The lane file's own words for the ending, made plain as a title is: the operator's, not a worker's.
        fail = body.get("fail")
        said.update(reason=code, fail=plain_title(fail) or None if isinstance(fail, str) else None)
    return said


def _pull_request(events: list[Event]) -> dict | None:
    """The latest pull request deliver or hand_back opened or found, and whether airlock asked for a draft."""
    found = None
    for event in events:
        body = event.body
        output = body.get("output") if event.kind == "stage_finished" else None
        if body.get("stage") in ("deliver", "hand_back") and isinstance(output, dict) and isinstance(output.get("url"), str):
            draft = output.get("draft")
            found = {"url": output["url"], "draft": draft if isinstance(draft, bool) else None}
    return found


def ended(facts: RunFacts, event: Event, events: list[Event], *,
          pipeline_ok: Callable[[str], bool] = lambda url: False) -> dict:
    """After graph_result. pipeline_ok says whether an address is one the lane's forge makes: no other is sent."""
    pipelines = [each.body.get("url") for each in events if each.kind == "pipeline" and each.seq < event.seq]
    pipeline = pipelines[-1] if pipelines and isinstance(pipelines[-1], str) and pipeline_ok(pipelines[-1]) else None
    summary = summarise([each for each in events if each.seq <= event.seq])
    result = event.body.get("result")
    return {**_common("run_ended", facts, event, events),
            "result": result if result in ("passed", "failed", "stopped") else None, **_reason(event.body),
            "pull_request": _pull_request([each for each in events if each.seq < event.seq]), "pipeline": pipeline,
            "iterations": summary.iterations, "rounds": summary.round, "wall_s": round(summary.duration_s, 1),
            "cost_usd": round(summary.cost_usd, 6)}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def refused(command: str, code: str, *, lane: str | None, run_id: str | None = None, ticket: str | None = None,
            title: str | None = None, held_by: str | None = None, problems: int | None = None,
            at: Callable[[], str] = _now) -> dict:
    """A refusal by run, resume or feedback before anything started. code is the refusal's fixed code; its words,
    which hold paths and figures, are never given here."""
    return {"schema": SCHEMA, "kind": "run_refused", "run_id": run_id, "at": at(), "ticket": ticket, "lane": lane,
            "title": plain_title(title), "command": command, "reason": code, "held_by": held_by, "problems": problems}


def sample(kind: str, lane: str) -> dict:
    """A made-up event of the kind, with every field a real one has, for `airlock notify --test`."""
    facts = RunFacts(run_id="test", ticket="TEST-1", lane=lane, title="A made-up ticket to test the receiver")
    at = _now()
    first = Event(1, at, "run_started", {"resumed": False})
    if kind == "run_started":
        made = started(facts, first, [first])
    elif kind == "attempt":
        tested = Event(2, at, "stage_finished", {"stage": "filter", "iteration": 1, "signal": "not_passed", "output": {
            "verdicts": [{"verdict": "met"}, {"verdict": "not met"}], "failing_all": 3}})
        made = attempt(facts, tested, [first, tested])
    elif kind == "run_ended":
        opened = Event(2, at, "stage_finished", {"stage": "hand_back", "iteration": 0, "signal": "handed_back",
                                                 "output": {"url": "https://example.invalid/pull/1", "draft": True}})
        result = Event(3, at, "graph_result", {"result": "failed", "code": "graph", "fail": "attempts_exhausted"})
        made = ended(facts, result, [first, opened, result])
    elif kind == "agreement_handed_back":
        facts = RunFacts(run_id="test", ticket="chunk-01", lane=lane, title=None)
        compared = Event(2, at, "stage_finished", {"stage": "compare", "iteration": 1, "signal": "not_agreed",
                                                   "output": {"cases": 8, "disagreed": 2, "undecided": 1}})
        made = handed_back(facts, compared, [first, compared])
    elif kind == "run_refused":
        made = refused("run", "lane_held", lane=lane, ticket=facts.ticket, title=facts.title, held_by="TEST-0-1",
                       run_id=facts.run_id)
    else:
        raise ValueError(f"there is no kind {kind}")
    return {**made, "test": True}
