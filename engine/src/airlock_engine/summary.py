"""A run, worked out from its events. Nothing here is stored; it is computed each time it is asked for."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from .crossing import NAME
from .faults import REFUSED, declined
from .ledger import Event

CHUNK = re.compile(r"[A-Za-z0-9._-]{1,128}")
HASH = re.compile(r"sha256:[0-9a-f]{64}")
READER = re.compile(r"read-[1-9][0-9]*")   # an agreement lane's reader stages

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
    cases: int | None = None       # a reader's: how many it was handed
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
    open: bool = True              # started, and not yet ended by its signal, a fault or the run's own ending
    beside: bool = False           # another stage started while this one was still open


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
    raises: list[tuple[str | None, float, float]] = field(default_factory=list)   # by auto_raise: a stage's cap, or None for the run's limit; from; to
    carried_on: bool = False       # the latest round began with a new cost limit, and no words of the owner's
    round_from: int = 1            # the latest round's first iteration
    agreement: dict | None = None  # an agreement run's latest comparison: its counts and the paths it wrote
    explained: dict | None = None  # a handed-back agreement run's latest explainer: its output, never its report
    wrote: dict | None = None      # a case writer's run: its counts for each criterion, never a case
    rechecked: dict | None = None  # an agreement run's checker: its output, counts and a reason, never a case
    also_met: list[str] = field(default_factory=list)  # a passed run's criteria outside its gate that it also meets
    by_person: list[str] = field(default_factory=list)  # a passed run's criteria for a person to judge
    gate: dict | None = None       # the latest intake's gate: own, carried, carried_from, left_out and because
    broke: list[str] = field(default_factory=list)     # carried criteria the latest tested attempt did not meet
    without_ci: bool = False       # delivered without the project's own CI deciding the pass
    stubs_later: int | None = None   # chunks from an older spec that the stubs wait for, when they were not tried
    judged: dict | None = None     # a judge run: what it judged (base, run) and, once read, its verdicts
    judges: list[dict] = field(default_factory=list)   # an agreement run's judge runs after its scenarios
    sabotage: list[dict] | None = None   # each criterion a saboteur tried: caught, escaped or void, with counts
    suspect: dict[str, int] | None = None   # carried_suspect: each chunk whose carried tests alone failed, and how many
    lessons: str | None = None     # the start of the hash of the lessons the run's workers are given
    drafted: dict | None = None    # the latest drafting of lessons after the run: its output, never a lesson
    review: dict | None = None     # the latest review of the change: its findings, or why there was none
    whole: dict | None = None      # and of the whole project, when it was due at this run's ticket
    over_size: dict | None = None  # the latest look at the lane's file size limit that found a file over it, and why
    went_back: bool = False        # the branch went back to an attempt that had passed and was sent round all the same
    proved: list[str] | None = None   # what the stubs record the run started on proved; None: no record
    pooled: dict[str, str | None] = field(default_factory=dict)   # a pool's chunks, each with its latest comparison
    mapped: dict | None = None     # an agreement run's map of marks: its counts and signal, or why there was none; never a test
    packs: dict[str, dict] = field(default_factory=dict)   # the checkers of what the map picked, by stage: output and signal
    checks: dict[str, dict] = field(default_factory=dict)   # a pool's checkers, by chunk: output and signal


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


def _chunks(body: dict) -> list[str]:
    """The chunks a pool's start, or a feedback round, names."""
    said = body.get("chunks")
    return [each for each in said if isinstance(each, str)] if isinstance(said, list) else []


def chunk_state(summary: Summary, chunk: str, running: bool) -> str:
    """One chunk's state in a pool: passed when its comparison agreed, whatever became of the pool's other chunks;
    otherwise the pool's own."""
    if summary.pooled.get(chunk) == "agreed":
        return "passed"
    return summary.result or ("running" if running else "interrupted")


def summarise(events: list[Event]) -> Summary:
    found = Summary()
    row: StageRow | None = None
    # The latest row of each stage and iteration: stages that work side by side have their events between each other's.
    latest: dict[tuple, StageRow] = {}
    last_call: dict[object, str] = {}   # conversation -> when its latest model call was recorded
    for event in events:
        body = event.body
        if event.kind in ("stage_finished", "model_call"):
            row = found.rows[-1] if found.rows else None
            if row is not None and row.stage != body.get("stage"):
                row = latest.get((body.get("stage"), body.get("iteration")), row)
        elif event.kind in ("graph_result", "run_closed", "run_started"):
            for each in found.rows:
                each.open = False
        if event.kind == "stage_finished" and (body.get("stage"), body.get("signal")) == ("hand_back", "handed_back"):
            found.handed_back = True
        elif (event.kind == "allowed" and body.get("by") == "auto_raise") or event.kind == "cap_raised":
            found.raises.append((body.get("stage"), float(body.get("from_usd") or 0.0), float(body.get("usd") or 0.0)))
        elif event.kind == "feedback":
            # Feedback reopens the run: from here it is not ended until its new round ends.
            found.round, found.handed_back = found.round + 1, False
            found.round_from = body.get("from_iteration", found.round_from)
            found.carried_on = body.get("carried_on") is True
            found.result, found.reason, found.closed = None, "", False
            found.agreement, found.explained, found.rechecked, found.mapped = None, None, None, None
            found.checks, found.packs = {}, {}
            for chunk in _chunks(body):
                found.pooled[chunk] = None
        if event.kind == "run_started" and isinstance(body.get("map"), dict) and body["map"].get("unused"):
            found.mapped = {"signal": "unused", "reason": body["map"]["unused"]}
        if event.kind == "stage_started":
            row = StageRow(seq=event.seq, stage=body["stage"], iteration=body["iteration"], at=event.at,
                           mode=body.get("mode"), trajectory=body.get("trajectory"))
            if (before := latest.get((row.stage, row.iteration))) is not None:
                before.open = False
            for each in found.rows:
                each.beside = each.beside or each.open
            latest[(row.stage, row.iteration)] = row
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
        elif event.kind == "stage_finished" and body.get("ended_by") == "booked_late" and row is not None:
            row.cost_usd += body.get("cost_usd") or 0.0   # more of what the stage had cost when it was cut off
        elif event.kind == "stage_finished" and row is not None:
            output = body.get("output") or {}
            row.signal, row.duration_s, row.open = body["signal"], body.get("duration_s"), False
            row.ended_by = body.get("ended_by")
            row.turns, row.tool_calls = output.get("turns"), output.get("tool_calls")
            row.cases = output.get("cases") if READER.fullmatch(str(row.stage)) else None
            # The turns shown are the tool calls the engine counted as the lines went by: the closing line's
            # num_turns starts again from a reminder the session set itself, so it can count 2 for 73 calls.
            if isinstance(row.tool_calls, int) and not isinstance(row.tool_calls, bool):
                row.turns = row.tool_calls
            row.output, row.summary = output.get("output_tokens") or 0, output.get("summary")
            row.cost_usd = body.get("cost_usd") or 0.0
            if output.get("url") is not None:
                found.pull_request = output["url"]
            if body.get("stage") == "compare" and isinstance(output.get("disagreed"), int):
                found.agreement, found.explained = output, None
            if body.get("stage") == "explain" and isinstance(output.get("explained"), bool):
                found.explained = output
            if body.get("stage") == "write_cases" and isinstance(output.get("counts"), dict):
                found.wrote = output
            if body.get("stage") == "map":
                found.mapped = {**output, "signal": body.get("signal")}
            if str(body.get("stage")).startswith("pack-"):
                found.packs[body["stage"]] = {**output, "signal": body.get("signal")}
            if body.get("stage") == "recheck":
                found.rechecked = {**output, "signal": body.get("signal")}
            if str(body.get("stage")).startswith("recheck-") and isinstance(output.get("chunk"), str):
                found.checks[output["chunk"]] = {**output, "signal": body.get("signal")}
            if body.get("stage") == "compare" and isinstance(output.get("chunks"), dict):
                for chunk, state in output["chunks"].items():
                    if isinstance(chunk, str) and isinstance(state, dict):
                        found.pooled[chunk] = state.get("signal") if isinstance(state.get("signal"), str) else None
            if body.get("stage") == "judgement" and isinstance(output.get("verdicts"), list):
                found.judged = {**(found.judged or {}), "verdicts": [
                    each for each in output["verdicts"] if isinstance(each, dict) and isinstance(each.get("id"), str)
                    and NAME.fullmatch(each["id"])], "commit": output.get("commit"),
                    "holdouts_hash": output.get("holdouts_hash")}
            if body.get("stage") in ("scenarios", "stubs") and type(output.get("later")) is int:
                found.stubs_later = output["later"]
            if body.get("stage") == "judge" and isinstance(output.get("judged"), list):
                found.judges = [each for each in output["judged"] if isinstance(each, dict)
                                and isinstance(each.get("lane"), str)]
            if body.get("stage") == "sabotage" and isinstance(output.get("tried"), list):
                found.sabotage = [each for each in output["tried"] if isinstance(each, dict)
                                  and isinstance(each.get("id"), str) and NAME.fullmatch(each["id"])
                                  and each.get("result") in ("caught", "escaped", "void")]
            if body.get("stage") == "prepare":
                found.lessons = lessons_short(output.get("lessons_hash"))
            if body.get("stage") == "draft_lessons":
                found.drafted = output
            if body.get("stage") == "review" and (body.get("signal") or output.get("reason") == REFUSED):
                found.review = output
            if body.get("stage") == "review_whole" and body.get("signal"):
                found.whole = output
            if body.get("stage") == "size":
                found.over_size = output if output.get("files") else None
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
            mine = latest.get((body.get("stage"), body.get("iteration")))
            if mine is not None:
                mine.open = False
                if mine is not found.rows[-1] and not mine.beside:
                    mine = None   # that stage had ended before the latest one began: the fault is of a new start
            (mine.faults if mine is not None else found.faults).append(said)
        elif event.kind == "run_started":
            found.result, found.reason, found.closed, found.suspect = None, "", False, None
            found.sabotage = None
            for chunk in _chunks(body):
                found.pooled.setdefault(chunk, None)
            if isinstance(body.get("judge"), dict):
                found.judged = {"base": body["judge"].get("base"), "run": body["judge"].get("run")}   # an earlier ending no longer describes the run
        elif event.kind == "graph_result":
            found.result, found.reason = body["result"], body.get("reason", "")
            also = body.get("also_met")
            found.also_met = [each for each in also if isinstance(each, str) and NAME.fullmatch(each)] \
                if found.result == "passed" and isinstance(also, list) else []
            person = body.get("by_person")
            found.by_person = [each for each in person if isinstance(each, str) and NAME.fullmatch(each)] \
                if found.result == "passed" and isinstance(person, list) else []
        elif event.kind == "carried_suspect":
            chunks = body.get("chunks")
            found.suspect = {name: count for name, count in chunks.items() if isinstance(name, str)
                             and CHUNK.fullmatch(name) and isinstance(count, int) and not isinstance(count, bool)} \
                if isinstance(chunks, dict) else {}
        elif event.kind == "stubs_record":
            found.proved = _ids(body.get("proved"))
        elif event.kind == "run_closed":
            found.closed = True
    found.cost_usd = sum(each.cost_usd for each in found.rows)
    # Going back to an earlier attempt takes an iteration's number and is no attempt of its own.
    went_back = {each.iteration for each in found.rows if each.stage == "restore"}
    found.went_back = bool(went_back)
    found.iterations = max((each.iteration for each in found.rows if each.iteration not in went_back), default=0)
    found.duration_s = _seconds(events[0].at, events[-1].at) if events else 0.0
    return found


def lessons_short(held: object) -> str | None:
    """The first twelve characters of the hash of the lessons a run was given, to tell runs apart by them; None for
    anything that is not such a hash."""
    return held.removeprefix("sha256:")[:12] if isinstance(held, str) and HASH.fullmatch(held) else None


def sabotage_lines(summary: Summary) -> list[str]:
    """One line for each criterion a saboteur tried: caught, with how many of its hidden tests failed; ESCAPED;
    or void, with why."""
    lines = []
    for each in summary.sabotage or []:
        failing, checks = each.get("failing"), each.get("checks")
        counted = isinstance(failing, int) and isinstance(checks, int)
        if each["result"] == "caught":
            lines.append(f"{each['id']}: caught" + (f" ({failing} of {checks} hidden tests failed)" if counted else ""))
        elif each["result"] == "escaped":
            lines.append(f"{each['id']}: ESCAPED: no hidden test failed")
        else:
            why = each.get("reason")
            if why == REFUSED:
                lines.append(f"{each['id']}: void ({declined('write this', each.get('model'))})")
                continue
            lines.append(f"{each['id']}: void" + (f" ({why})" if isinstance(why, str) and NAME.fullmatch(why) else ""))
    return lines


def judge_line(summary: Summary) -> str | None:
    """A judge run's finding in one line: what it judged, on which hidden tests, how many delivered criteria are met,
    and each that now fails with its counts. None for any other run, or one that judged nothing."""
    judged = summary.judged
    if judged is None or "verdicts" not in judged:
        return None
    base = judged.get("base") if isinstance(judged.get("base"), str) and NAME.fullmatch(judged["base"]) else "the base"
    what = (f"{judged['run']}'s branch merged into {base}" if isinstance(judged.get("run"), str)
            and NAME.fullmatch(judged["run"]) else base)
    commit = judged.get("commit")
    at = f" at {commit[:12]}" if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40,64}", commit) else ""
    held = judged.get("holdouts_hash")
    tests = f" on hidden tests {held[:19]}…" if isinstance(held, str) and re.fullmatch(r"sha256:[0-9a-f]+", held) else ""
    verdicts = judged["verdicts"]
    met = sum(1 for each in verdicts if each.get("verdict") == "met")
    line = f"Judged {what}{at}{tests}: {met} of {len(verdicts)} delivered criteria met."
    failing = [f"{each['id']} ({_counted(each.get('failing'))} of {_counted(each.get('checks'))} checks)"
               for each in verdicts if each.get("verdict") != "met"]
    return line + (f" Now failing: {', '.join(failing)}." if failing else "")


def _counted(value: object) -> str:
    return str(value) if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else "?"
