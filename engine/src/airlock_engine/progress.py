"""Whether a ticket's attempts are getting anywhere, worked out by the host from what the run has recorded: no model is
asked, and nothing of it is told to a worker (airlock-lab design note 2026-12-31-airlock-keep-work-over-budget-design.md,
4a). Each attempt is compared with the best so far in its round. MOST in a row without progress end the ticket."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from . import review
from .ledger import Event

MOST = 3   # attempts in a row without progress that end a ticket
# How far an attempt got, from low to high. Within a step, less left is further.
NOT_BUILT, NOT_MET, CI_FAILED, SENT_BACK, DONE = range(1, 6)
COUNTS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}

Signals = Mapping[tuple[str, int], str]
Outputs = Mapping[tuple[str, int], dict]


@dataclass(frozen=True)
class Attempt:
    iteration: int
    step: int                 # 0: it made no new commit
    left: int | None          # what is counted on its step; None when that is not known, or nothing is counted there
    progress: bool
    circle: bool = False      # its files are those of an earlier attempt of the round
    back: bool = False        # a finding that had been put right was found in it again


def _size(value: object) -> int | None:
    return len(value) if isinstance(value, list) else None


def _place(signals: Signals, outputs: Outputs, n: int) -> tuple[int, int | None] | None:
    """The step an attempt reached, and what is left on it. None while its verdict is not in."""
    def output(stage: str) -> dict:
        return outputs.get((stage, n)) or {}

    if signals.get(("collect", n)) == "no_commit":
        return 0, None
    if signals.get(("validate", n)) == "build_failed":
        return NOT_BUILT, None
    if signals.get(("filter", n)) == "not_passed":
        left = output("filter").get("failing_all")
        return NOT_MET, left if isinstance(left, int) else None
    if signals.get(("filter", n)) != "passed":
        return None
    if signals.get(("pipeline", n)) == "failed":
        return CI_FAILED, _size(output("pipeline").get("jobs"))
    over = signals.get(("size", n)) == "over"
    if over or signals.get(("review", n)) in ("send_back", "held"):
        return SENT_BACK, len(_sent(outputs, n)) + (len(_long(signals, outputs, n)))
    return DONE, 0


def _sent(outputs: Outputs, n: int) -> list[dict]:
    said = outputs.get(("review", n))
    return [each for key in ("sent", "held") for each in review.shown(said, key)]


def _long(signals: Signals, outputs: Outputs, n: int) -> set[str]:
    """The files an attempt was sent round for, for their length."""
    files = (outputs.get(("size", n)) or {}).get("files") if signals.get(("size", n)) == "over" else None
    return {str(each.get("path")) for each in files if isinstance(each, dict)} if isinstance(files, list) else set()


def _key(finding: dict) -> tuple:
    return finding.get("file"), finding.get("question")   # the same finding, as raised.py tells it


def _righted(outputs: Outputs, before: int, n: int) -> set[tuple]:
    """Of what attempt `before` was sent back for, what attempt n has put right: changed, and not found again. A note of
    a low risk is no such finding again, unless the one sent back was low too."""
    said = outputs.get(("review", n)) or {}
    if not isinstance(said.get("findings"), list):
        return set()
    now = [each for key in ("findings", "ours") for each in review.shown(said, key)]
    sent = review.shown(outputs.get(("review", before)), "sent")
    ends = said.get("answered") if isinstance(said.get("answered"), list) else []
    return {_key(each) for each, end in zip(sent, ends) if end == "changed" and not any(
        _key(other) == _key(each) and (other.get("risk") != "low" or each.get("risk") == "low") for other in now)}


def attempts(signals: Signals, outputs: Outputs, start: int = 1,
             tree: Callable[[str], str | None] | None = None) -> list[Attempt]:
    """Every attempt of the round that began at `start` whose verdict is in, in order. `tree` gives a commit's files as
    one hash, for a run recorded before collect kept it."""
    found: list[Attempt] = []
    best: tuple[int, int | None] | None = None
    trees: set[str] = set()
    righted: set[tuple] = set()
    reviewed: int | None = None   # the latest attempt that was sent back for something
    for n in sorted({n for stage, n in signals if stage == "collect" and n >= start}):
        place = _place(signals, outputs, n)
        if place is None:
            continue
        step, left = place
        if step == 0:
            found.append(Attempt(n, 0, None, False))
            continue
        collected = outputs.get(("collect", n)) or {}
        files = collected.get("tree") or (tree(collected["after"]) if tree is not None and collected.get("after") else None)
        circle = files in trees if files else False
        if files:
            trees.add(files)
        back = whole = False
        if reviewed is not None and step >= SENT_BACK:
            right = _righted(outputs, reviewed, n)
            asked = {_key(each) for each in review.shown(outputs.get(("review", reviewed)), "sent")}
            long = _long(signals, outputs, reviewed)
            whole = bool(asked or long) and asked <= right and not long & _long(signals, outputs, n)
            righted |= right
        if step == SENT_BACK:
            back = any(_key(each) in righted for each in _sent(outputs, n))
            reviewed = n
        # What is not known is never held against an attempt.
        further = best is None or step > best[0] or (step == best[0] and step != NOT_BUILT and (
            left is None or best[1] is None or left < best[1]))
        found.append(Attempt(n, step, left, (further or whole) and not circle and not back, circle, back))
        if best is None or step > best[0] or (step == best[0] and left is not None
                                              and (best[1] is None or left < best[1])):
            best = place
    return found


def in_a_row(made: list[Attempt]) -> int:
    """How many attempts, the last included, have gone by without progress."""
    count = 0
    for each in reversed(made):
        if each.progress:
            break
        count += 1
    return count


def stuck(made: list[Attempt]) -> bool:
    return in_a_row(made) >= MOST


def _listed(numbers: list[int]) -> str:
    said = [str(each) for each in numbers]
    many = f"{', '.join(said[:-1])} and {said[-1]}" if len(said) > 1 else said[0]
    return f"attempt{'s' if len(said) > 1 else ''} {many}"


def _counted(number: int, what: str) -> str:
    return f"{COUNTS.get(number, number)} {what}{'' if number == 1 else 's'}"


def reached(each: Attempt, *, plain: bool = False) -> str:
    """How far an attempt got, in fixed words. plain gives no count of the hidden checks."""
    if each.step == 0:
        return "no new commit"
    if each.step == NOT_BUILT:
        return "it did not build"
    if each.step == NOT_MET:
        return ("not every criterion met" if plain or each.left is None
                else f"it built, {_counted(each.left, 'check')} failing")
    if each.step == CI_FAILED:
        return "every criterion met, the project's own pipeline failing"
    if each.step == SENT_BACK:
        return f"every criterion met, {_counted(each.left or 0, 'finding')} open"
    return "nothing left"


def said(made: list[Attempt], *, plain: bool = False) -> str:
    """What was seen of a round that got no further, for the owner."""
    count = in_a_row(made)
    known = [each for each in made if each.step]
    line = f"{COUNTS.get(count, str(count)).capitalize()} attempts brought it no further."
    if known:
        top = max(each.step for each in known)
        best = min((each for each in known if each.step == top),
                   key=lambda each: (each.left is None, each.left or 0, each.iteration))
        line += f" The best was attempt {best.iteration}: {reached(best, plain=plain)}."
    tail = made[len(made) - count:]
    if circles := [each.iteration for each in tail if each.circle]:
        line += f" The files went back to those of an earlier attempt in {_listed(circles)}."
    if back := [each.iteration for each in tail if each.back]:
        line += f" A finding that had been put right came back in {_listed(back)}."
    if none := [each.iteration for each in tail if not each.step]:
        line += f" There was no new commit in {_listed(none)}."
    return line


def judged(events: Iterable[Event]) -> list[Attempt]:
    """The attempts of a run's latest round, read from its events."""
    signals: dict[tuple[str, int], str] = {}
    outputs: dict[tuple[str, int], dict] = {}
    start = 1
    for event in events:
        body = event.body
        if event.kind == "feedback" and isinstance(body.get("from_iteration"), int):
            start = body["from_iteration"]
        elif event.kind == "iteration_restarted":
            for key in [key for key in signals if key[1] == body.get("iteration")]:
                del signals[key], outputs[key]
        elif event.kind == "stage_finished" and body.get("signal") is not None:
            key = (body["stage"], body["iteration"])
            signals[key], outputs[key] = body["signal"], body.get("output") or {}
    return attempts(signals, outputs, start)


def seen(events: Iterable[Event]) -> str | None:
    """For the report: what was seen of a round that got no further; None for any other."""
    made = judged(events)
    return said(made) if stuck(made) else None
