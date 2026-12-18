"""A run, worked out from its events. Nothing here is stored; it is computed each time it is asked for."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .crossing import NAME
from .ledger import Event

DETAIL = 150   # the longest fault detail kept


@dataclass
class StageRow:
    seq: int                       # the stage_started event's number
    stage: str
    iteration: int
    at: str
    mode: str | None = None        # worker stages: fresh or resumed
    trajectory: str | None = None
    signal: str | None = None      # None while the stage is running, or when it never finished
    ended_by: str | None = None    # what cut a worker stage short, or ended it at its limit
    duration_s: float | None = None
    turns: int | None = None
    tool_calls: int | None = None
    summary: str | None = None     # the path of the worker's closing summary
    calls: int = 0
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    cache_write_1h: int = 0
    cost_usd: float = 0.0
    cold: bool = False             # resumed, and the first call read under half its input from the cache
    gap_s: float | None = None     # resumed: seconds since the conversation's previous model call
    faults: list[str] = field(default_factory=list)


@dataclass
class Summary:
    rows: list[StageRow] = field(default_factory=list)
    result: str | None = None      # passed, failed or stopped; None while running or after a crash
    reason: str = ""
    closed: bool = False
    cost_usd: float = 0.0
    iterations: int = 0
    duration_s: float = 0.0
    faults: list[str] = field(default_factory=list)   # faults raised before any stage had started
    pull_request: object = None    # the address of the pull request a stage opened or found, as its output gave it
    round: int = 1                 # 1, and one more for each time the owner gave feedback
    handed_back: bool = False      # the latest round's hand_back stage opened or found a pull request
    round_from: int = 1            # the latest round's first iteration
    agreement: dict | None = None  # an agreement run's latest comparison: its counts and the paths it wrote
    explained: dict | None = None  # a handed-back agreement run's latest explainer: its output, never its report
    rechecked: dict | None = None  # an agreement run's checker: its output, counts and a reason, never a case
    also_met: list[str] = field(default_factory=list)  # a passed run's criteria outside its gate that it also meets
    by_person: list[str] = field(default_factory=list)  # a passed run's criteria for a person to judge
    gate: dict | None = None       # the latest intake's gate: own, carried, carried_from, left_out and because
    broke: list[str] = field(default_factory=list)     # carried criteria the latest tested attempt did not meet
    without_ci: bool = False       # delivered without the project's own CI deciding the pass


def _seconds(start: str, end: str) -> float:
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def clock(seconds: float) -> str:
    whole = round(seconds)
    return f"{whole} s" if whole <= 60 else f"{whole // 60} min {whole % 60:02d} s"


def _ids(value: object) -> list[str]:
    return [each for each in value if isinstance(each, str) and NAME.fullmatch(each)] if isinstance(value, list) else []


def _gate(output: dict) -> dict | None:
    """What an intake recorded of the gate's makeup, ids only, and the owner's reason for leaving any out. An intake
    from before carrying recorded only the gate."""
    if not isinstance(output.get("gate"), list) or "own" not in output:
        return None
    because = output.get("because")
    return {"gate": _ids(output.get("gate")), "own": _ids(output.get("own")), "carried": _ids(output.get("carried")),
            "carried_from": _ids(output.get("carried_from")), "left_out": _ids(output.get("left_out")),
            "because": because if isinstance(because, str) else None}


def summarise(events: list[Event]) -> Summary:
    found = Summary()
    row: StageRow | None = None
    last_call: dict[object, str] = {}   # conversation -> when its latest model call was recorded
    for event in events:
        body = event.body
        if event.kind == "stage_finished" and (body.get("stage"), body.get("signal")) == ("hand_back", "handed_back"):
            found.handed_back = True
        elif event.kind == "feedback":
            # Feedback reopens the run: from here it is not ended until its new round ends.
            found.round, found.handed_back = found.round + 1, False
            found.round_from = body.get("from_iteration", found.round_from)
            found.result, found.reason, found.closed = None, "", False
            found.agreement, found.explained, found.rechecked = None, None, None
        if event.kind == "stage_started":
            row = StageRow(seq=event.seq, stage=body["stage"], iteration=body["iteration"], at=event.at,
                           mode=body.get("mode"), trajectory=body.get("trajectory"))
            found.rows.append(row)
        elif event.kind == "model_call" and row is not None:
            session = body.get("session")
            if row.calls == 0 and row.mode == "resumed":
                total = body["input"] + body["cache_read"] + body["cache_write"]
                row.cold = total > 0 and body["cache_read"] * 2 < total
                row.gap_s = _seconds(last_call[session], event.at) if session in last_call else None
            row.calls += 1
            row.input += body["input"]
            row.cache_read += body["cache_read"]
            row.cache_write += body["cache_write"]
            row.cache_write_1h += body.get("cache_write_1h", 0)
            last_call[session] = event.at
        elif event.kind == "stage_finished" and row is not None:
            output = body.get("output") or {}
            row.signal, row.duration_s = body["signal"], body.get("duration_s")
            row.ended_by = body.get("ended_by")
            row.turns, row.tool_calls = output.get("turns"), output.get("tool_calls")
            row.output, row.summary = output.get("output_tokens") or 0, output.get("summary")
            row.cost_usd = body.get("cost_usd") or 0.0
            if output.get("url") is not None:
                found.pull_request = output["url"]
            if body.get("stage") == "compare" and isinstance(output.get("disagreed"), int):
                found.agreement, found.explained = output, None
            if body.get("stage") == "explain" and isinstance(output.get("explained"), bool):
                found.explained = output
            if body.get("stage") == "recheck":
                found.rechecked = {**output, "signal": body.get("signal")}
            if body.get("stage") == "deliver":
                found.without_ci = output.get("waited_for_ci") is False
            if body.get("stage") == "intake" and body.get("signal") == "accepted":
                found.gate = _gate(output)
            if body.get("stage") == "filter" and isinstance(output.get("verdicts"), list):
                found.broke = [each["id"] for each in output["verdicts"] if isinstance(each, dict)
                               and each.get("carried") is True and each.get("verdict") != "met"
                               and isinstance(each.get("id"), str) and NAME.fullmatch(each["id"])]
        elif event.kind == "fault":
            detail = (str(body["detail"]).strip().splitlines() or [""])[0]
            detail = detail if len(detail) <= DETAIL else detail[:DETAIL - 3] + "..."   # cut before the response is joined on
            said = f"{body['kind']}: {detail}; {body['response']}"
            # A fault raised before its stage started (the budget, a stage's `given`) belongs to no open row.
            mine = row is not None and (row.stage, row.iteration) == (body.get("stage"), body.get("iteration"))
            (row.faults if mine else found.faults).append(said)
        elif event.kind == "run_started":
            found.result, found.reason, found.closed = None, "", False   # an earlier ending no longer describes the run
        elif event.kind == "graph_result":
            found.result, found.reason = body["result"], body.get("reason", "")
            also = body.get("also_met")
            found.also_met = [each for each in also if isinstance(each, str) and NAME.fullmatch(each)] \
                if found.result == "passed" and isinstance(also, list) else []
            person = body.get("by_person")
            found.by_person = [each for each in person if isinstance(each, str) and NAME.fullmatch(each)] \
                if found.result == "passed" and isinstance(person, list) else []
        elif event.kind == "run_closed":
            found.closed = True
    found.cost_usd = sum(each.cost_usd for each in found.rows)
    found.iterations = max((each.iteration for each in found.rows), default=0)
    found.duration_s = _seconds(events[0].at, events[-1].at) if events else 0.0
    return found
