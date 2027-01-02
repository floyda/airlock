"""What a person is shown about a run. Everything here is read from the ledger and the files it points to; nothing is written.

Text that did not come from the engine (a fault's detail, a refusal's reason, a ticket's title, what a worker wrote) is
printed as plain lines cut to a length, as `watch` does it.
"""
from __future__ import annotations

import re
import threading
import unicodedata
from collections.abc import Callable
from datetime import date

from . import (agreement, agreement_files, control, filesize, lanes, lessons, person, pool, prices, progress, raised, review,
               tickets, unfinished)
from .faults import REFUSED, declined, why_not
from .ledger import Chain, Event, Ledger, Run
from . import maps
from .stages import draft_lessons, explain, recheck, write_cases
from .stages import review as reviewer
from .summary import READER, StageRow, Summary, chunk_state, clock, judge_line, sabotage_lines, summarise
from .watch import LONG, one_line

HEAD = f"{'':28}{'time':>12}  {'signal':<12}{'turns':>6}{'in':>10}{'out':>10}{'cache r':>12}{'cache w':>12}{'hit':>6}{'cost':>9}"
FAULT = 260         # the longest fault shown: its kind, a cut detail and its response
REVIEWED = 1_900     # the longest of a reviewer's findings shown: its place and its texts
MAX_SUMMARY = 20_000    # the most of a worker's closing summary that is read
MAX_SUMMARY_LINES = 60  # the most lines of it that are shown
METER_LIMIT_S = 2       # the longest a report waits for the meter's total


def state(summary: Summary, running: bool) -> str:
    return summary.result or ("running" if running else "interrupted")


def _heading(run: Run, summary: Summary, running: bool) -> str:
    """The run's first line: its id, lane and state, and its round once the owner has given feedback."""
    rounded = f"  round {summary.round}{'' if summary.carried_on else ' (feedback given)'}" if summary.round > 1 else ""
    return f"{run.run_id}  {run.lane}  {state(summary, running)}{rounded}"


def _budgets(events: list[Event]) -> dict:
    starts = [event.body.get("budgets") or {} for event in events if event.kind == "run_started"]
    return starts[-1] if starts else {}


def _label(row: StageRow) -> str:
    stage = one_line(row.stage, 24)
    return f"{stage} ({one_line(row.mode, 12)})" if row.mode else stage


def _names(value: object) -> str:
    items = value if isinstance(value, list) else [value]
    return ", ".join(one_line(item, 80) for item in items[:20]) + (f" and {len(items) - 20} more" if len(items) > 20 else "")


def _left(events: list[Event]) -> list[str]:
    """What the run's latest close said was left behind; a resume after it sweeps those first, so it says nothing."""
    lines: list[str] = []
    closes = [event for event in events if event.kind in ("run_closed", "run_started")]
    for event in closes[-1:]:
        if event.kind != "run_closed":
            continue
        if event.body.get("sandboxes_left"):
            lines.append(f"Sandboxes left behind: {_names(event.body['sandboxes_left'])}")
        if event.body.get("list_failed"):
            lines.append(f"The sandboxes could not be listed ({one_line(event.body['list_failed'], 40)}); others may be left behind.")
        if event.body.get("record_failed"):
            lines.append(f"The run's recorded sandboxes could not be read ({one_line(event.body['record_failed'], 40)}).")
    return lines


def _agreed_run(events: list[Event]) -> bool:
    """Whether the run is an agreement lane's, as its start recorded."""
    return any(event.kind == "run_started" and "agree" in event.body for event in events)


def _readers(events: list[Event]) -> int | None:
    """How many readers an agreement run has, as its latest start recorded; None for any other run."""
    starts = [event.body.get("agree") for event in events if event.kind == "run_started"]
    said = starts[-1] if starts and isinstance(starts[-1], dict) else None
    return len(said["readers"]) if said is not None and isinstance(said.get("readers"), list) else None


def _count(value: object) -> str:
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else "?"


def _agreement(run: Run, summary: Summary) -> list[str]:
    """An agreement run's latest comparison: its chunk, round and counts, and where it wrote. Never a case."""
    if summary.wrote is not None:
        return [one_line(line, LONG) if not line.startswith("  ") else "  " + one_line(line.strip(), LONG)
                for line in write_cases.lines(summary.wrote)]
    said = summary.agreement
    if said is None:
        return []
    if isinstance(said.get("chunks"), dict):
        return _pool(summary, said)
    lines = [f"agreement: chunk {one_line(run.ticket, 64)}, round {_count(said.get('round'))}: "
             f"{_count(said.get('cases'))} cases, {_count(said.get('disagreed'))} disagreed, "
             f"{_count(said.get('undecided'))} undecided"]
    return lines + _mapped(summary) + _compared(summary.rechecked, said) + _explained(summary.explained)


def _mapped(summary: Summary) -> list[str]:
    """What the map of marks did in an agreement run: how many older tests it picked and how many it left out, and what
    the checkers of those it picked cost; or why every older test was checked. Counts only."""
    said = summary.mapped
    if said is None:
        return []
    if said.get("signal") != "picked":
        detail = said.get("detail")
        why = maps.said(said.get("reason"), one_line(detail, LONG) if isinstance(detail, str) else "")
        return [f"map: not used, the checkers looked at every older test ({why})"]
    spent = sum(row.cost_usd for row in summary.rows if str(row.stage).startswith("pack-"))
    packs = _count(said.get("packs"))
    lines = [f"map: {_count(said.get('picked'))} of {_count(said.get('older'))} older tests picked, {_count(said.get('left'))} "
             f"left out; {packs} {'checker' if str(packs) == '1' else 'checkers'} ${spent:.2f}"]
    for name, each in summary.packs.items():
        if each.get("signal") != "touched":
            lines.append(f"{one_line(name, 24)}: no list, so every test of it was read again "
                         f"({why_not(each, recheck.REASONS, 'the check did not finish')})")
    return lines


def _sessions(summary: Summary) -> list[str]:
    """How many cases each reader session of an agreement run held, and what its readers cost together, whatever became
    of them: whether fuller sessions split more, or cost more, is then to be seen."""
    held: dict[int, tuple[int, float]] = {}
    for row in summary.rows:
        if READER.fullmatch(str(row.stage)):
            cases, cost = held.get(row.iteration, (0, 0.0))
            held[row.iteration] = (max(cases, row.cases if isinstance(row.cases, int) else 0), cost + row.cost_usd)
    each = [f"{cases} case{'s' if cases != 1 else ''}, ${cost:.2f}" for cases, cost in held.values() if cases or cost]
    return [f"reader sessions, the readers of each counted together: {len(each)} ({'; '.join(each)})"] if each else []


STATES = {"agreed": "agreed", "not_agreed": "handed back"}


def _pool(summary: Summary, said: dict) -> list[str]:
    """A pool's latest comparison: its round and counts, then each chunk on its own, as a run of its own would show
    it."""
    states = said["chunks"]
    lines = [f"agreement: pool of {len(states)} chunks, round {_count(said.get('round'))}: "
             f"{_count(said.get('cases'))} cases, {_count(said.get('disagreed'))} disagreed, "
             f"{_count(said.get('undecided'))} undecided", *_mapped(summary)]
    explained = summary.explained or {}
    each_explained = explained.get("chunks") if isinstance(explained.get("chunks"), dict) else {}
    for chunk in sorted(states):
        state = states[chunk] if isinstance(states[chunk], dict) else {}
        word = STATES.get(state.get("signal"), "not finished")
        lines.append(f"{one_line(chunk, 64)}: {word}, {_count(state.get('cases'))} cases, "
                     f"{_count(state.get('disagreed'))} disagreed, {_count(state.get('undecided'))} undecided")
        lines += ["  " + line for line in _compared(summary.checks.get(chunk), state)
                  + _explained(each_explained.get(chunk))]
    return lines


def _compared(checked: dict | None, said: dict) -> list[str]:
    """What the checker carried, the second look, and where the comparison wrote."""
    lines = _rechecked(checked, said)
    if said.get("reason") == REFUSED and isinstance(said.get("refused_by"), list):
        lines += [f"not compared: reader {_count(each.get('reader'))}: {declined('read this', each.get('model'))}"
                  for each in said["refused_by"] if isinstance(each, dict)]
    relooked, again = said.get("relooked"), said.get("split_again")
    if isinstance(relooked, int) and isinstance(again, int) and relooked > 0:
        lines.append(f"second look: {relooked} cases split; on a second look {relooked - again} agreed and {again} "
                     "split again" + (", which very likely shows a gap in the specification" if again else ""))
    if said.get("answers"):
        lines.append(f"answers: {one_line(said['answers'], LONG)}")
    if said.get("report"):
        lines.append(f"report: {one_line(said['report'], LONG)}")
    return lines


def _explained(explained: dict | None) -> list[str]:
    """Where the explainer wrote, or why it did not."""
    lines: list[str] = []
    if explained is not None:
        if explained.get("explained") and explained.get("file"):
            lines.append(f"explanation: {one_line(explained['file'], LONG)}")
        else:
            why = why_not(explained, explain.REASONS, "the explainer did not finish")
            if explained.get("reason") == "error" and explained.get("error_type"):
                why += f": {one_line(explained['error_type'], 64)}"
                if explained.get("error_file"):
                    why += f"; see {one_line(explained['error_file'], LONG)}"
            lines.append(f"explained: no ({why})")
    return lines


def _rechecked(checked: dict | None, compared: dict) -> list[str]:
    """The checker's part of an agreement run: how many cases were read again and how many carried, and its cost; or
    why every case was read."""
    if checked is None:
        return []
    cost = checked.get("cost_usd")
    spent = f"${cost:.2f}" if isinstance(cost, (int, float)) and not isinstance(cost, bool) else "$?"
    if checked.get("signal") != "touched":
        why = why_not(checked, recheck.REASONS, "the check did not finish")
        return [f"rechecked: no, every case was read ({why}); checker {spent}"]
    carried = compared.get("carried")
    carried = checked.get("carried") if carried is None else carried
    if compared.get("read_whole"):
        carried = 0
    touched = checked.get("touched")
    lines = [f"rechecked: {_count(touched)} {'case' if touched == 1 else 'cases'} listed and read again, "
             f"{_count(carried)} carried" + (f"; the map left out {_count(checked.get('left'))}" if checked.get("mapped")
                                               else f"; checker {spent}")]
    if checked.get("format_fits") is not None:
        lines.append(f"answer format changed: all {_count(checked['format_fits'])} agreed answers fit it")
    sampled = compared.get("sampled", checked.get("sampled"))
    if isinstance(sampled, int) and not isinstance(sampled, bool) and sampled > 0:
        differed = compared.get("differed")
        left = checked.get("sampled_left") if checked.get("mapped") else None
        by_map = f" ({left} of them left out by the map)" if isinstance(left, int) and left else ""
        who = "checker and the map" if by_map else "checker"
        if compared.get("read_whole") or (isinstance(differed, int) and differed > 0):
            lines.append(f"sample: {_count(sampled)} cases the {who} left out read as well{by_map}, {_count(differed)} "
                         "differed, so every case was read")
        elif differed == 0:
            lines.append(f"sample: {_count(sampled)} cases the {who} left out read as well{by_map}, none differed")
        else:
            lines.append(f"sample: {_count(sampled)} cases the {who} left out drawn to read as well{by_map}")
    return lines


def escaped(text: str) -> str:
    """Text a model wrote, safe to print: every control character but the line break shown as an escape, so it
    cannot move the terminal's cursor, clear it or change its title. A tab is four spaces."""
    def one(char: str) -> str:
        if char == "\n":
            return char
        if char == "\t":
            return "    "
        if unicodedata.category(char) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
            code = ord(char)
            return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"
        return char
    return "".join(one(char) for char in text.replace("\r\n", "\n"))


def _explanation(summary: Summary) -> list[str]:
    """The latest explanation of a handed-back agreement run, read from the host as text and escaped."""
    explained = summary.explained
    if explained is None or not explained.get("explained") or not isinstance(explained.get("file"), str):
        return []
    try:
        with open(explained["file"], "rb") as file:
            text = file.read(explain.MAX_BYTES + 1024).decode("utf-8", errors="replace")
    except OSError:
        return ["", f"The explanation is not at {one_line(explained['file'], LONG)}."]
    return ["", f"Why they disagreed ({one_line(explained['file'], LONG)}):", "", *escaped(text).rstrip("\n").split("\n")]


def status_text(run: Run, events: list[Event], *, running: bool) -> str:
    summary = summarise(events)
    now = state(summary, running)
    lines = [_heading(run, summary, running)]
    if now in ("passed", "failed"):
        lines.append(f"time: {clock(summary.duration_s)}   cost: ${summary.cost_usd:.2f}   iterations: {summary.iterations}")
        if now == "failed":
            lines.append(f"failed: {one_line(summary.reason, LONG)}")
        lines += _agreement(run, summary)
        if now == "failed" and summary.reason == "not_agreed":
            lines.append(f"give feedback: airlock feedback {run.run_id} FILE, or run the chunk again")
        elif now == "failed" and _agreed_run(events) and agreement.carries_on(events):
            lines.append(f"carry it on, with what had finished kept: airlock resume {run.run_id} --usd N")
        elif now == "failed" and not _agreed_run(events) and summary.handed_back and control.ended_on_money(events):
            lines.append(f"carry it on, from the work on its branch: airlock resume {run.run_id} --usd N")
        if summary.pull_request is not None:
            lines.append(f"pull request: {one_line(summary.pull_request, LONG)}")
        return "\n".join(lines + _left(events)) + "\n"
    # Stages side by side have a line each; with none at work, the one that started last.
    for row in [each for each in summary.rows if each.open] or summary.rows[-1:]:
        where = f"stage: {_label(row)}"
        readers = _readers(events)
        if readers is not None:
            # An agreement run: its stages are its readers, side by side, then compare, once in each round.
            number = row.stage.removeprefix("read-")
            if row.stage.startswith("read-") and number.isdigit():
                where += f" (reader {number} of {readers})"
            where += f", round {summary.round}"
        elif row.iteration:
            # A later round allows the lane's iterations again, so its iteration is counted from the round's first.
            within = row.iteration - summary.round_from + 1 if summary.round > 1 else row.iteration
            where += f", iteration {within} of {one_line(_budgets(events).get('iterations', '?'), 12)}"
            if summary.round > 1:
                where += f" in round {summary.round}"
        lines.append(where)
    calls = sum(row.calls for row in summary.rows)
    tokens = sum(row.input + row.cache_read + row.cache_write for row in summary.rows)
    lines.append(f"time: {clock(summary.duration_s)}   cost so far: ${summary.cost_usd:.2f}   model calls: {calls}"
                 f"   tokens in: {tokens:,}")
    lines += _left(events)
    # An agreement run that cannot be resumed is run again by its chunk, and a pool's chunks by a run of the lane.
    chunk = "" if run.ticket == pool.TICKET else f" {one_line(run.ticket, 64)}"
    if run.ticket == write_cases.TICKET:
        chunk = ""
    again = (f"airlock run --lane {one_line(run.lane, 64)}{chunk}"
             if run.ticket == write_cases.TICKET or _agreed_run(events) and not agreement.carries_on(events)
             else f"airlock resume {run.run_id}")
    if now == "stopped":
        lines.append(f"needs a person: {one_line(summary.reason, LONG)}. Then: {again}")
    elif now == "interrupted":
        lines.append(f"no runner is working on it. To carry on: {again}")
    return "\n".join(lines) + "\n"


def _meter_key(events: list[Event]) -> str | None:
    """The run's key to the meter when its latest start was on a `cap: meter` lane, else None."""
    starts = [event.body for event in events if event.kind == "run_started"]
    keys = [body["meter_key"] for body in starts if isinstance(body.get("meter_key"), str)]
    if not starts or not keys or (starts[-1].get("budgets") or {}).get("cap") != "meter":
        return None
    return keys[0]


def _asked(total: Callable[[str], float], key: str) -> float | None:
    """The meter's total for the run, or None when it did not answer within METER_LIMIT_S. A meter that hangs
    is left to its thread, which ends with the process."""
    said: list[float] = []

    def ask() -> None:
        try:
            said.append(float(total(key)))
        except Exception:
            pass

    thread = threading.Thread(target=ask, daemon=True)
    thread.start()
    thread.join(METER_LIMIT_S)
    return said[0] if said else None


def _metered(run: Run, events: list[Event], ledger_usd: float, total: Callable[[str], float] | None) -> list[str]:
    """For a run on a `cap: meter` lane, the meter's total over all days beside the ledger's: where they differ,
    the meter's is the one the hard cap counts."""
    key = _meter_key(events)
    if key is None:
        return []
    ours = f"the ledger's: ${ledger_usd:.2f}."
    if total is None:
        return [f"The meter's total for the run: not known, the meter was not asked; {ours}"]
    usd = _asked(total, f"{key}:{run.run_id}")
    if usd is None:
        return [f"The meter's total for the run: not known, the meter did not answer; {ours}"]
    return [f"The meter's total for the run, over all days: ${usd:.2f}; {ours}"]


def hit_rate(read: int, sent: int) -> str:
    """What share of the input was read from the cache, as a whole percentage; a dash when nothing was sent."""
    return f"{read * 100 // sent}%" if sent else "-"


def _sent(row: StageRow) -> int:
    """Every input token the stage's model calls sent: plain, read from the cache and written to it."""
    return row.input + row.cache_read + row.cache_write


def _row(row: StageRow, *, active: bool = False) -> str:
    if row.signal is None and row.duration_s is None:
        return f"  {_label(row):<26}{'-':>12}  {'running' if active else 'did not finish'}"
    # A stage with a duration and no signal was cut short: it has a cost, and something that ended it.
    signal = one_line(row.signal, 12) if row.signal is not None else "cut short"
    text = f"  {_label(row):<26}{clock(row.duration_s or 0):>12}  {signal:<12}"
    if row.calls or row.turns is not None or row.cost_usd:
        text += (f"{row.turns if row.turns is not None else '-':>6}{row.input:>10,}{row.output:>10,}"
                 f"{row.cache_read:>12,}{row.cache_write:>12,}{hit_rate(row.cache_read, _sent(row)):>6}"
                 f"{f'${row.cost_usd:.2f}':>9}")
        if row.cold:
            text += "   cold" + (f" after {clock(row.gap_s)}" if row.gap_s is not None else "")
    if row.ended_by == "killed":
        text += "   the engine was killed; counted from its trajectory"
    elif row.ended_by == "called_off":
        text += "   stopped, since a stage beside it ended the run"
    elif row.ended_by:
        text += f"   ended by {one_line(row.ended_by, 12)}"
    return text.rstrip()


def _whose(stage: str) -> str:
    """Who wrote a stage's closing summary, as the report names them: on an agreement run, a reader or the checker."""
    if stage.startswith("read-") and stage[5:].isdigit():
        return f"Reader {stage[5:]}'s"
    if stage == "recheck" or stage.startswith(("recheck-", "pack-")):
        return "The checker's"
    return {"explain": "The explainer's", "write_cases": "The case writer's", "sabotage": "The saboteur's",
            "review": "The reviewer's", "review_whole": "The reviewer's",
            "draft_lessons": "The drafter's"}.get(stage, "Worker's")


def _met_cases(stage: str) -> bool:
    """Whether the stage's worker was given case inputs, every one or those of a chunk. Its closing summary can then
    name what the hidden tests try, and whoever reads a report may write the tickets. The explainer's is no such
    summary: it speaks of a round that the owner has to settle."""
    return stage == "write_cases" or stage.startswith(("read-", "recheck"))


def _closing(row: StageRow) -> list[str]:
    """What the worker wrote at the end of an iteration, line by line and each line plain and capped."""
    try:
        with open(row.summary, "rb") as file:
            said = file.read(MAX_SUMMARY).decode("utf-8", errors="replace")
    except (OSError, TypeError, ValueError):
        return []
    lines = ["> " + one_line(line, LONG) for line in said.rstrip().splitlines()]
    shown = lines[:MAX_SUMMARY_LINES]
    return ["", f"{_whose(row.stage)} closing summary (iteration {row.iteration}):", *shown,
            *([f"... {len(lines) - len(shown)} more lines not shown"] if len(lines) > len(shown) else [])]


def quality_lines(summary: Summary, events: list[Event]) -> list[str]:
    """What the lane's `quality` found: the files delivered over the size limit and why, the reviewer's findings on the
    change, those on the whole project when it was read in this run, and what became of each that went back."""
    lines = []
    if summary.result == "passed":
        signals, outputs = {}, {}
        for event in events:
            if event.kind == "stage_finished" and event.body.get("signal") is not None:
                key = (event.body["stage"], event.body["iteration"])
                signals[key], outputs[key] = event.body["signal"], event.body.get("output") or {}
        lines += [one_line(each, LONG) for each in filesize.lines(filesize.final(signals, outputs))]
        if summary.went_back:
            lines.append("What was delivered is an earlier attempt that had passed, before the worker was sent round to "
                         "shorten a file or for the reviewer's findings: no attempt after it passed.")
    elif summary.review is not None and raised.record(events).open():
        lines.append("Not delivered while what the review found is open: see \"Why this needs a person\" in the draft "
                     "pull request.")
    for title, said in (("Review of the change", summary.review), ("Review of the whole project", summary.whole)):
        found = review.lines(said, reviewer.REASONS)
        if len(found) == 1:
            lines.append(f"{title}: {one_line(found[0], REVIEWED)}")
        elif found:
            lines += [f"{title}:", *(f"  {n}. {one_line(each, REVIEWED)}" for n, each in enumerate(found, start=1))]
    return lines + [one_line(each, REVIEWED) for each in raised.run_lines(events)]


def lessons_lines(summary: Summary, waiting: int = 0) -> list[str]:
    """Which lessons the run's workers were given, by the start of their hash; what became of drafting more after it;
    and how many drafted for the lane wait for the owner. Never a lesson's words."""
    lines = [f"The workers were given the owner's lessons (hash {summary.lessons})."] if summary.lessons is not None else []
    said = summary.drafted
    if said is not None and (count := said.get("suggested")):
        lines.append(f"After the run, {count} lesson{'s were' if count != 1 else ' was'} drafted for you.")
    elif said is not None:
        why = why_not(said, draft_lessons.REASONS, "the drafter did not finish")
        lines.append(f"No lessons were drafted: {why}.")
    return lines + ([f"On this lane, {_waiting(waiting)}"] if waiting else [])


def _waiting(count: int) -> str:
    return (f"{count} suggested lesson{'s wait' if count != 1 else ' waits'} for you in "
            f".airlock/{lessons.SUGGESTED}.")


WITHOUT_CI = "Delivered without waiting for the project's own CI."


def gate_lines(summary: Summary, person: list[str] | None = None) -> list[str]:
    """What the run was judged on, when it carried or left out criteria; which carried criteria the last tested
    attempt broke, when the run did not pass; and on a pass, what a person is to judge and whether the project's own
    CI decided it."""
    lines: list[str] = []
    made = summary.gate
    if made is not None and (made["carried"] or made["left_out"]):
        sources = made["carried_from"]
        span = sources[0] if len(sources) == 1 else f"{sources[0]} to {sources[-1]}" if sources else "earlier tickets"
        line = (f"Judged on {len(made['gate'])} criteria: {len(made['own'])} its own, {len(made['carried'])} carried "
                f"from {span}")
        if made["left_out"]:
            line += f" (left out: {', '.join(made['left_out'])}, because {one_line(made['because'] or '', LONG)})"
        lines.append(line + ".")
    if summary.result != "passed" and summary.broke:
        lines.append(f"Not met, though earlier tickets delivered {'it' if len(summary.broke) == 1 else 'them'}: "
                     f"{', '.join(summary.broke)}.")
    if summary.by_person and person:
        # Each one's latest verdict, as the ledger keeps it (person.py), in place of the bare list.
        lines += [f"For a person to judge: {one_line(each, LONG)}." for each in person]
    elif summary.by_person:
        lines.append(f"For a person to judge: {', '.join(summary.by_person)}.")
    if summary.result == "passed" and summary.without_ci:
        lines.append(WITHOUT_CI)
    if summary.proved is not None and made is not None:
        if unproved := [each for each in made["gate"] if each not in summary.proved]:
            lines.append(f"Not proved by stubs: {', '.join(unproved)} (a stub may pass some of "
                         f"{'its' if len(unproved) == 1 else 'their'} tests).")
    if summary.stubs_later:
        lines.append(f"Stubs not tried yet: the hidden tests still hold {summary.stubs_later} chunk(s) from an older "
                     "spec; the run that agrees the last of them tries the stubs on everything.")
    if (judged := judge_line(summary)) is not None:
        lines.append(judged)
    for each in summary.judges:
        lane = one_line(each["lane"], 64)
        if isinstance(each.get("skipped"), str):
            lines.append(f"Not judged after the scenarios: lane {lane}: {one_line(each['skipped'], LONG)}.")
        else:
            said = one_line(each.get("said") or f"{each.get('result')}", LONG)
            lines.append(f"Judged after the scenarios, lane {lane} ({one_line(each.get('run'), 64)}): {said}")
    return lines


def report_text(run: Run, events: list[Event], *, running: bool = False,
                meter_total: Callable[[str], float] | None = None, person: list[str] | None = None,
                waiting: int = 0, sent_back: list[str] | None = None) -> str:
    """Time, tokens and cost for each stage of each iteration, the total, and where the cache had gone cold.
    For a run on a `cap: meter` lane, the meter's total too, asked of `meter_total` when it is given. `person`, when
    given, is where each by_person criterion stands (person.lines); `waiting` is how many suggested lessons wait for
    the owner (lessons.waiting); `sent_back` is what the lane's reviewers have sent back so far (raised.lane_lines)."""
    summary = summarise(events)
    lines = [_heading(run, summary, running), HEAD]
    lines += [f"fault (no stage was running): {one_line(fault, FAULT)}" for fault in summary.faults]
    previous = 0
    for row in summary.rows:
        active = running and row.open and summary.result is None
        if row.iteration != previous:
            lines.append(f"iteration {row.iteration}" if row.iteration else "then")
            previous = row.iteration
        lines.append(_row(row, active=active))
        lines += [f"    fault: {one_line(fault, FAULT)}" for fault in row.faults]
    turns = sum(row.turns or 0 for row in summary.rows)
    read, sent = sum(row.cache_read for row in summary.rows), sum(_sent(row) for row in summary.rows)
    lines.append(f"{'total':<28}{clock(summary.duration_s):>12}  {'':<12}{turns:>6}{'':>44}"
                 f"{hit_rate(read, sent) if sent else '':>6}{f'${summary.cost_usd:.2f}':>9}")
    resumes = sum(1 for event in events if event.kind == "run_started" and event.body.get("resumed"))
    notes = [f"The run was resumed {resumes} time{'s' if resumes != 1 else ''}."] if resumes else []
    notes += [f"Iteration {one_line(event.body.get('iteration'), 12)} was restarted: {one_line(event.body.get('reason'), LONG)}."
              for event in events if event.kind == "iteration_restarted"]
    notes += _left(events)
    notes += connection_lines(events)
    notes += limit_lines(run, summary, events)
    notes += _agreement(run, summary)
    notes += _sessions(summary)
    notes += gate_lines(summary, person)
    notes += lessons_lines(summary, waiting)
    notes += quality_lines(summary, events)
    notes += [one_line(each, REVIEWED) for each in sent_back or []] if summary.review is not None else []
    if summary.sabotage:
        notes.append("Sabotage: " + "; ".join(sabotage_lines(summary)) + ".")
        if any(each["result"] == "escaped" for each in summary.sabotage):
            notes.append("An escape means the hidden tests did not catch a deliberate break: the saboteur's diff is in "
                         "the run's folder. Add a case through the agreement lane that it would fail, or note that "
                         "the change does not break the criterion as the specification reads.")
    if summary.suspect:
        named = ", ".join(f"{chunk} ({count} test{'s' if count != 1 else ''})"
                          for chunk, count in sorted(summary.suspect.items()))
        notes.append("Every failing hidden test was carried by recheck, not read again. Agree these chunks whole: "
                     f"{named}. Then run the ticket again.")
    if summary.also_met:
        notes.append(f"Outside its gate, this work also meets {', '.join(summary.also_met)}.")
    if summary.pull_request is not None:
        notes.append(f"Pull request: {one_line(summary.pull_request, LONG)}")
    notes += _metered(run, events, summary.cost_usd, meter_total)
    if notes:
        lines += ["", *notes]
    written = sum(row.cache_write for row in summary.rows)
    long_lived = sum(row.cache_write_1h for row in summary.rows)
    if written:
        life = "a one-hour" if long_lived == written else "a five-minute" if long_lived == 0 else "a mixed"
        lines += ["", f"Cache written with {life} life."]
    if sent:
        lines.append(f"Cache hit rate: {hit_rate(read, sent)} of input tokens were read from the cache "
                     f"({read:,} of {sent:,}).")
    lines += ["", "Costs are Claude Code's own figures at API prices. A subscription is not billed per run."]
    lines += _explanation(summary)
    kept = [row for row in summary.rows if row.summary]
    for row in reversed(kept):
        if _met_cases(row.stage):
            lines += ["", f"{_whose(row.stage)} closing summary may speak of what the hidden tests try, so it is not "
                          f"shown to whoever writes the tickets: {one_line(row.summary, LONG)}"]
            break
        if closing := _closing(row):
            lines += closing
            break
    return "\n".join(lines) + "\n"


def _number(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _times(count: int) -> str:
    return {1: "once", 2: "twice"}.get(count, f"{count} times")


def limit_lines(run: Run, summary: Summary, events: list[Event]) -> list[str]:
    """What the run's limits did: each raise of what it may spend, what became of the work of a worker that was stopped,
    what a ticket that got no further was seen to do, and how one that ran out of money is carried on."""
    lines = []
    for event in events:
        if event.kind == "allowed" and event.body.get("by") == "auto_raise":
            lines.append(f"Its limit was raised by the lane's auto_raise, to ${_number(event.body.get('usd')):.2f}.")
        elif event.kind == "allowed":
            lines.append(f"The owner allowed it ${_number(event.body.get('usd')):.2f} in all.")
        elif event.kind == "cap_raised":
            lines.append(f"The {one_line(event.body.get('stage'), 24)} stage's cap was raised from "
                         f"${_number(event.body.get('from_usd')):.2f} to ${_number(event.body.get('usd')):.2f}.")
        elif event.kind == unfinished.EVENT:
            said = unfinished.line(event.body)
            lines.append(f"{said[0].upper()}{said[1:]}.")
    if summary.result == "failed" and not _agreed_run(events):
        if (seen := progress.seen(events)) is not None:
            lines.append(seen)
        if summary.handed_back and control.ended_on_money(events):
            lines.append(f"To carry it on: airlock resume {run.run_id} --usd N")
    return lines


def connection_lines(events: list[Event]) -> list[str]:
    """One line on the run's dropped connections, when it had any: how often, how long it waited, the stages run
    again, and what the dropped stages had spent. Read from the ledger's own events: no wording of a worker's."""
    waits = sum(1 for event in events if event.kind == "network_waiting")
    stops = sum(1 for event in events if event.kind == "fault" and event.body.get("kind") == "connection_lost"
                and event.body.get("response") == "stop")
    if not waits and not stops:
        return []
    back = [event for event in events if event.kind == "network_back"]
    waited = sum(_number(event.body.get("waited_s")) for event in back)
    lost = sum(_number(event.body.get("cost_usd")) for event in events
               if event.kind == "stage_finished" and event.body.get("ended_by") == "connection")
    stages = sorted({one_line(event.body.get("stage"), 24) for event in back})
    again = (f"ran {len(back)} stage{'s' if len(back) != 1 else ''} again ({', '.join(stages)})" if back
             else "ran no stage again")
    return [f"The connection was lost {_times(waits + stops)}; the run waited {clock(waited)} and {again} "
            f"(${lost:.2f} spent by the stages it cut short)."]


def _prepared(events: list[Event]) -> dict:
    return next((event.body.get("output") or {} for event in reversed(events) if event.kind == "stage_finished"
                 and event.body.get("stage") == "prepare"), {})


class _Moved:
    """Whether the base branch has moved past a passed run's tested base commit while its pull request is open: one
    `git ls-remote` a lane and one question a run, asked only when the base has moved. Never raises."""

    def __init__(self, forges: Callable[[lanes.Repo], object] | None) -> None:
        self.forges, self.tips = forges, {}

    def line(self, name: str, lane: lanes.Lane, run_id: str, summary: Summary, events: list[Event]) -> str | None:
        if self.forges is None or summary.result != "passed":
            return None
        prepared = _prepared(events)
        tested, branch = prepared.get("base_commit"), prepared.get("branch")
        if not isinstance(tested, str) or not isinstance(branch, str):
            return None
        try:
            asked = self.forges(lane.repo)
            if name not in self.tips:
                self.tips[name] = asked.branch_tip(lane.repo.name, lane.repo.base)
            if self.tips[name] in (None, tested) or asked.pr_state(lane.repo.name, branch) != "open":
                return None
        except Exception:
            return None   # a list never waits on, or fails for, the forge
        return (f"    {lane.repo.base} has moved since this was tested; "
                f"`airlock judge --lane {name} {run_id}`")


def chain_text(chain: Chain, *, head: bool = False) -> str:
    """The ledger's hash chain in one line; with `head`, the last link's hash and, for an older ledger, since when."""
    if chain.problem is not None:
        return f"ledger: chain BROKEN: {one_line(chain.problem, LONG)}"
    if not chain.present:
        return "ledger: no chain yet; the next command that writes to it starts one"
    said = f"ledger: chain intact ({chain.links} link{'' if chain.links == 1 else 's'})"
    if head and chain.since is not None:
        said += f"; chain starts at {chain.since}, and shows no change made before then to the {chain.older} older rows"
    return said + (f"; head {chain.head}" if head and chain.head else "")


def list_text(config: lanes.Config, ledger: Ledger | None,
              forges: Callable[[lanes.Repo], object] | None = None) -> str:
    """One line for each ticket in each lane: its id, title, and the state of its latest run; under a passed run
    whose pull request is open, whether the base branch has moved since it was tested (asked of `forges`, when
    given); and the lane's latest judge run."""
    from . import judge   # here, not at the top: judge needs control, as this module does
    runs = ledger.runs() if ledger is not None else []
    moved = _Moved(forges)
    lines: list[str] = []
    for name, lane in config.lanes.items():
        lines.append(name)
        for file in tickets.load_all(lane.tickets):
            try:
                ticket = tickets.load(file)
            except tickets.TicketError as exc:
                lines.append(f"  {one_line(file.name, 64)}  cannot be read: {one_line(exc, LONG)}")
                continue
            mine = [run for run in runs if run.ticket == ticket.id and run.lane == name]
            title = one_line(ticket.title, 80)
            if not mine:
                lines.append(f"  {ticket.id}  {title}  none")
                continue
            latest = mine[-1]
            running = control.is_locked(control.home(config) / "runs" / latest.run_id)
            events = ledger.events(latest.run_id)
            summary = summarise(events)
            rounded = f", round {summary.round}" if summary.round > 1 else ""
            lines.append(f"  {ticket.id}  {title}  {state(summary, running)} ({latest.run_id}{rounded})")
            if not running and (said := moved.line(name, lane, latest.run_id, summary, events)) is not None:
                lines.append(said)
        judged = [run for run in runs if run.lane == name and run.ticket == judge.TICKET
                  and judge.is_judge_run(ledger.events(run.run_id))]
        if judged:
            latest = judged[-1]
            running = control.is_locked(control.home(config) / "runs" / latest.run_id)
            summary = summarise(ledger.events(latest.run_id))
            found = judge_line(summary)
            lines.append(f"  judged  {state(summary, running)} ({latest.run_id})" + (f": {found}" if found else ""))
        if lane.sabotage is not None:
            lines += _sabotage_totals(ledger, [run for run in runs if run.lane == name])
        if count := lessons.waiting(control.home(config), name):
            lines.append(f"  lessons  {_waiting(count)}")
        lines += [f"  person  {one_line(each, LONG)}" for each in person.lines(config, ledger, name, forges)]
    for name, lane in config.joint.items():
        lines.append(name)
        mine = [run for run in runs if run.lane == name]
        if not mine:
            lines.append(f"  {', '.join(lane.inputs)}  none")
            continue
        latest = mine[-1]
        running = control.is_locked(control.home(config) / "runs" / latest.run_id)
        lines.append(f"  {', '.join(lane.inputs)}  {state(summarise(ledger.events(latest.run_id)), running)} ({latest.run_id})")
    for name, lane in config.agree.items():
        lines.append(name)
        ours = [run for run in runs if run.lane == name]
        summaries = {run.run_id: summarise(ledger.events(run.run_id)) for run in ours}
        for chunk in agreement_files.chunks(lane.agree.cases):
            # A chunk's runs: its own, and each pool that read it.
            mine = [run for run in ours if run.ticket == chunk or chunk in summaries[run.run_id].pooled]
            if not mine:
                lines.append(f"  {chunk}  none")
                continue
            latest = mine[-1]
            running = control.is_locked(control.home(config) / "runs" / latest.run_id)
            summary = summaries[latest.run_id]
            rounded = f", round {summary.round}" if summary.round > 1 else ""
            said = chunk_state(summary, chunk, running) if summary.pooled else state(summary, running)
            lines.append(f"  {chunk}  {said} ({latest.run_id}{rounded})")
        lines += _agreed_specs(lane.agree) + _few_cases(lane.agree)
        if lane.agree.recheck is not None and (found := _sample_totals(ledger, [r for r in runs if r.lane == name])):
            lines.append(found)
    return "\n".join(lines) + "\n"


def _few_cases(lane: lanes.Agree) -> list[str]:
    """On a lane with a case writer, the criteria with fewer cases than it asks for, each with how many it has."""
    if lane.writer is None:
        return []
    try:
        found = write_cases.counts(lane)
    except tickets.TicketError:
        return []   # `check` says why
    few = [f"{name} {each['cases']}" for name, each in found.items() if each["cases"] < lane.writer.each]
    return [f"  cases  fewer than {lane.writer.each}: {one_line(', '.join(few), LONG)}"] if few else []


def _agreed_specs(lane: lanes.Agree) -> list[str]:
    """Which commit of the specification each chunk was last agreed on, one line for each commit: what an edit to the
    specification is compared with, given without opening the answers (the review-spec skill goes by it)."""
    found: dict[str | None, list[str]] = {}
    for chunk in agreement_files.chunks(lane.cases):
        try:
            commit = recheck.agreed(lane.answers, chunk).get("spec_commit")
        except recheck.Whole:
            continue   # never agreed
        found.setdefault(commit if isinstance(commit, str) else None, []).append(chunk)
    return [f"  spec  agreed on {f'commit {one_line(commit[:12])}' if commit else 'files that were in no commit'}: "
            f"{len(chunks)} chunk{'s' if len(chunks) != 1 else ''} ({one_line(', '.join(chunks), LONG)})"
            for commit, chunks in found.items()]


def _sabotage_totals(ledger: Ledger, runs: list[Run]) -> list[str]:
    """A ticket lane's sabotage record over all its runs, one line for each criterion tried: tried, caught,
    escaped and void."""
    counts: dict[str, dict[str, int]] = {}
    for run in runs:
        for each in summarise(ledger.events(run.run_id)).sabotage or []:
            mine = counts.setdefault(each["id"], {"caught": 0, "escaped": 0, "void": 0})
            mine[each["result"]] += 1
    return [f"  sabotage  {ident}: tried {sum(mine.values())}, caught {mine['caught']}, escaped {mine['escaped']}, "
            f"void {mine['void']}" for ident, mine in sorted(counts.items())]


def _sample_totals(ledger: Ledger, runs: list[Run]) -> str | None:
    """An agreement lane's sample of what its checker carried, over all its runs: how many cases were drawn, how many
    differed, and how many chunks were read whole because of it. None when nothing was ever sampled."""
    sampled = differed = whole = 0
    for run in runs:
        said = summarise(ledger.events(run.run_id)).agreement or {}
        drawn, found = said.get("sampled"), said.get("differed")
        if not isinstance(drawn, int) or isinstance(drawn, bool) or drawn <= 0:
            continue
        sampled += drawn
        differed += found if isinstance(found, int) and not isinstance(found, bool) else 0
        whole += 1 if said.get("read_whole") else 0
    if not sampled:
        return None
    return (f"  sampled  {sampled} cases the checker left out read as well, {differed} differed, {whole} chunks read "
            "whole")


def spend_text(config: lanes.Config, ledger: Ledger | None, *, today: date | None = None) -> str:
    """What the lane file's runs spent, from its own ledger, by lane: today, the last 7 days (today and the six days
    before) and in all, by the local calendar. A stage's cost is counted on the day it finished, as report counts it."""
    from datetime import datetime, timedelta
    today = today or datetime.now().astimezone().date()
    week = today - timedelta(days=6)
    names = [*config.lanes, *config.joint, *config.agree]
    spent: dict[str, list[float]] = {}
    dropped = [0.0, 0.0, 0.0]   # spent by stages a dropped connection cut short, in the totals above
    for run in ledger.runs() if ledger is not None else []:
        for event in ledger.events(run.run_id):
            if event.kind != "stage_finished" or not event.body.get("cost_usd"):
                continue
            try:
                day = datetime.fromisoformat(event.at).astimezone().date()
            except ValueError:
                continue
            cost = float(event.body["cost_usd"])
            row = spent.setdefault(run.lane, [0.0, 0.0, 0.0])
            row[0] += cost if day == today else 0.0
            row[1] += cost if week <= day <= today else 0.0
            row[2] += cost
            if event.body.get("ended_by") == "connection":
                dropped[0] += cost if day == today else 0.0
                dropped[1] += cost if week <= day <= today else 0.0
                dropped[2] += cost
    order = [name for name in names if name in spent] + sorted(name for name in spent if name not in names)
    width = max([len("total"), *(len(one_line(name, 40)) for name in order)])
    lines = [f"spend from this lane file's ledger, by local day; today is {today.isoformat()}",
             f"{'lane':<{width}}  {'today':>9}  {'last 7 days':>11}  {'in all':>9}"]
    totals = [0.0, 0.0, 0.0]
    for name in order:
        row = spent[name]
        totals = [a + b for a, b in zip(totals, row)]
        lines.append(f"{one_line(name, 40):<{width}}  {f'${row[0]:.2f}':>9}  {f'${row[1]:.2f}':>11}  {f'${row[2]:.2f}':>9}")
    lines.append(f"{'total':<{width}}  {f'${totals[0]:.2f}':>9}  {f'${totals[1]:.2f}':>11}  {f'${totals[2]:.2f}':>9}")
    if any(dropped):
        lines.append(f"lost to dropped connections, in the total: {f'${dropped[0]:.2f}'} today, "
                     f"{f'${dropped[1]:.2f}'} in the last 7 days, {f'${dropped[2]:.2f}'} in all")
    lines += ["", *breakdown_text(breakdown(ledger, today=today))]
    return "\n".join(lines) + "\n"


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def breakdown(ledger: Ledger | None, *, today: date | None = None, days: int = 7) -> list[dict]:
    """Where the last `days` days' model spend went, one row for each stage and model, from the ledger's model calls
    and the sessions' closing lines: sessions, cost at list prices, cache hit rate, the share of cost that was cache
    writes and how much of those were written for an hour, output tokens, failed tool calls and calls to a tool that
    does not exist. A call is counted on the local day it was recorded.

    A session's output tokens are its closing line's (session_finished); a stage recorded before that event existed
    gives its own output_tokens. The figure in a model call is the stream's early count, used only when neither is
    there."""
    from datetime import datetime, timedelta
    today = today or datetime.now().astimezone().date()
    first = today - timedelta(days=days - 1)
    rows: dict[tuple[str, str], dict] = {}

    def row(stage: object, model: object) -> dict:
        if isinstance(stage, str) and re.fullmatch(r"(recheck|pack)-[1-9][0-9]*", stage):
            stage = "recheck"   # a pool's checkers, one for each chunk or each pack, are one line
        key = (one_line(stage, 24) if stage else "?", one_line(model, 40) if model else "?")
        return rows.setdefault(key, {"stage": key[0], "model": key[1], "sessions": set(), "input": 0, "cache_read": 0,
                                     "cache_write": 0, "cache_write_1h": 0, "output": 0,
                                     "tool_calls": 0, "failed": 0, "unknown": 0, "reminders": 0})

    def recent(event: Event) -> bool:
        try:
            return first <= datetime.fromisoformat(event.at).astimezone().date() <= today
        except ValueError:
            return False

    for run in ledger.runs() if ledger is not None else []:
        models: dict[object, str] = {}   # a session -> the model of its first call: the model its closing line counts for
        # Each stage being walked, by its name (several work side by side): its row, and whether its closing line was seen.
        walked: dict[object, dict] = {}
        for event in ledger.events(run.run_id):
            body = event.body
            stage = walked.get(body.get("stage"))
            if event.kind == "stage_started":
                walked[body.get("stage")] = {"row": None, "closed": False, "early": 0}
            elif event.kind == "model_call" and recent(event):
                mine = row(body.get("stage"), body.get("model"))
                session = body.get("session")
                models.setdefault(session, body.get("model"))
                mine["sessions"].add((run.run_id, session))
                for key in ("input", "cache_read", "cache_write", "cache_write_1h"):
                    mine[key] += _count(body.get(key))
                if stage is not None:
                    stage["early"] += _count(body.get("output"))
                    stage["row"] = stage["row"] or mine
            elif event.kind == "session_finished" and recent(event):
                session = body.get("session")
                mine = row(body.get("stage"), models.get(session) or (stage["row"]["model"] if stage and stage["row"]
                                                                       else None))
                mine["sessions"].add((run.run_id, session))
                mine["output"] += _count(body.get("output"))
                mine["tool_calls"] += _count(body.get("tool_calls"))
                errors = body.get("tool_errors")
                mine["failed"] += sum(_count(each) for each in errors.values()) if isinstance(errors, dict) else 0
                mine["unknown"] += _count(body.get("unknown_tools"))
                mine["reminders"] += 1 if body.get("reminder") is True else 0
                if stage is not None:
                    stage["closed"] = True
            elif event.kind == "stage_finished" and recent(event) and stage is not None:
                output = body.get("output") if isinstance(body.get("output"), dict) else {}
                if stage["row"] is not None and not stage["closed"]:
                    stage["row"]["output"] += (_count(output.get("output_tokens")) if "output_tokens" in output
                                               else stage["early"])
                walked.pop(body.get("stage"), None)
    found: list[dict] = []
    for each in rows.values():
        output = each["output"]
        price = dict(input=each["input"], cache_read=each["cache_read"], cache_write=each["cache_write"],
                     cache_write_1h=each["cache_write_1h"])
        cost = prices.cost(each["model"], output=output, **price)
        writes = prices.cost(each["model"], cache_write=each["cache_write"], cache_write_1h=each["cache_write_1h"])
        sent = each["input"] + each["cache_read"] + each["cache_write"]
        found.append({"stage": each["stage"], "model": each["model"], "sessions": len(each["sessions"]),
                      "cost_usd": round(cost, 4), "hit": each["cache_read"] / sent if sent else None,
                      "writes_share": writes / cost if cost else None,
                      "hour_share": each["cache_write_1h"] / each["cache_write"] if each["cache_write"] else None,
                      "output": output, "tool_calls": each["tool_calls"], "failed": each["failed"],
                      "unknown": each["unknown"], "reminders": each["reminders"]})
    return sorted(found, key=lambda each: (-each["cost_usd"], each["stage"], each["model"]))


def _share(value: object) -> str:
    return f"{round(value * 100)}%" if isinstance(value, float) else "-"


def breakdown_text(rows: list[dict], days: int = 7) -> list[str]:
    """The breakdown as lines under spend's table: one for each stage and model."""
    if not rows:
        return [f"by stage and model, last {days} days: no model calls"]
    stage_w = max(len("stage"), *(len(each["stage"]) for each in rows))
    model_w = max(len("model"), *(len(each["model"]) for each in rows))
    lines = [f"by stage and model, last {days} days, at list prices; writes: the share of cost that was cache writes, "
             "1h: the share of those written for an hour",
             f"{'stage':<{stage_w}}  {'model':<{model_w}}  {'sessions':>8}  {'cost':>9}  {'hit':>4}  {'writes':>6}  "
             f"{'1h':>4}  {'output':>10}  {'tools':>6}  {'failed':>6}  {'unknown':>7}"]
    for each in rows:
        lines.append(f"{each['stage']:<{stage_w}}  {each['model']:<{model_w}}  {each['sessions']:>8}  "
                     f"{'$' + format(each['cost_usd'], '.2f'):>9}  {_share(each['hit']):>4}  "
                     f"{_share(each['writes_share']):>6}  {_share(each['hour_share']):>4}  {each['output']:>10,}  "
                     f"{each['tool_calls']:>6}  {each['failed']:>6}  {each['unknown']:>7}")
    if reminded := sum(each["reminders"] for each in rows):
        lines.append(f"{reminded} session{'s' if reminded != 1 else ''} set a reminder for later")
    return lines
