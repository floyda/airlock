"""What became of the findings a reviewer had sent back to the worker, worked out from a run's events each time it is
asked for: changed or disputed, or still open. From it come the parts of the pull request, what the next review is told
of the last, and what keeps coming back on a lane (airlock-lab design note
2026-12-30-airlock-review-sends-faults-back-design.md)."""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from . import review
from .faults import REFUSED
from .ledger import Event, Ledger
from .lessons import NOT_TICKETS

ENDS = ("changed", "disputed")
SAID = {"changed": "changed by the worker", "disputed": "disputed by the worker", "open": "still open"}
FIXED_TWICE = 2   # tickets one kind of finding was put right on, from which it is worth a rule
SHOWN = 5         # the kinds the report counts, the commonest first


@dataclass
class Raised:
    """One finding that was sent back, and its end: `changed` when the worker committed a change to the file it names or
    to the one its cause names,
    `disputed` when the worker finished and left it, and `open` when no later attempt passed or no worker finished."""
    finding: dict
    end: str = "open"
    review: int = 0   # which of the run's reviews sent it back, counted from 0


@dataclass
class Record:
    """A run's reviews, in the order they were made, with one whose model declined, which stopped the run."""
    raised: list[Raised] = field(default_factory=list)    # every finding sent back, oldest first
    last: list[Raised] = field(default_factory=list)      # those the latest review to send any back sent
    reviews: list[dict] = field(default_factory=list)     # each review of the change's output
    whole: dict | None = None                             # the reading of the whole project made in this run
    left: list[dict] = field(default_factory=list)        # what the last review to be made had to have put right

    def disputed(self) -> list[dict]:
        """The findings whose latest end is that the worker left them."""
        ends = {_key(each.finding): each for each in self.raised}
        return [each.finding for each in ends.values() if each.end == "disputed"]

    def fixed(self) -> list[dict]:
        """The findings put right, as far as the host can see: the code was changed, and of the reviews made after that
        none raised the same file and question again. A note of a low risk is no such finding, unless the one that was
        sent back was low too: it is about something else, or what is left is not worth a round."""
        return [each.finding for each in self.raised if each.end == "changed" and (after := [
                    output for output in self.reviews[each.review + 1:] if isinstance(output.get("findings"), list)])
                and not any(_key(other) == _key(each.finding) and (other.get("risk") != "low" or each.finding.get("risk") == "low")
                            for output in after for key in ("findings", "ours")
                            for other in review.shown(output, key))]

    def refused(self) -> bool:
        """Whether the last review was declined by its model: nothing is ready to merge until another is made."""
        return bool(self.reviews) and self.reviews[-1].get("reason") == REFUSED

    def open(self) -> list[dict]:
        """The findings that nothing is delivered over: no review has seen them put right, and the worker has not disputed
        them, or has disputed one of a high risk, which a person settles."""
        disputed = self.disputed()
        return [each for each in self.left if stands(each, disputed)]


def _key(finding: dict) -> tuple[str, int]:
    return finding["file"], finding["question"]


def silenced(finding: dict, disputed: Iterable[dict]) -> bool:
    """Whether the worker has already disputed this: the same file and question. A dispute over how code is written
    does not silence a fault, which says that the code does the wrong thing."""
    return any(_key(each) == _key(finding) and not (review.is_fault(finding) and not review.is_fault(each))
               for each in disputed)


def stands(finding: dict, disputed: Iterable[dict]) -> bool:
    """Whether a finding holds a ticket back, as the reviewer last rated it: the worker's word does not settle a high
    risk (the owner, 30 December 2026)."""
    return finding.get("risk") == "high" or not silenced(finding, disputed)


def _finished(events: Iterable[Event]) -> Iterator[tuple[str, str, dict]]:
    """Each stage that finished, in order, without those of an iteration that was started again."""
    kept: list[tuple[int, str, str, dict]] = []
    for event in events:
        body = event.body
        if event.kind == "iteration_restarted":
            kept = [each for each in kept if each[0] != body.get("iteration")]
        elif event.kind == "stage_finished":
            output = body.get("output") if isinstance(body.get("output"), dict) else {}
            if body.get("signal") is not None or review.refused(body.get("stage"), output):
                kept.append((body["iteration"], body["stage"], body.get("signal") or "", output))
    for _, stage, signal, output in kept:
        yield stage, signal, output


def record(events: Iterable[Event]) -> Record:
    found = Record()
    tried = finished = False
    for stage, signal, output in _finished(events):
        if stage == "implement":
            finished = finished or signal == "done"
        elif stage == "collect":   # a commit that was refused is a try all the same
            tried = tried or signal == "new_commit" or bool(output.get("refused"))
        elif stage == review.WHOLE:
            found.whole = output
        elif stage == "review":
            found.reviews.append(output)
            answered = output.get("answered")
            if isinstance(answered, list):
                for each, end in zip(found.last, answered):
                    each.end = end if end in ENDS else "open"
            found.last = [Raised(each, review=len(found.reviews) - 1) for each in review.shown(output, "sent")]
            found.raised += found.last
            if "reason" not in output:   # a review that was not done has settled nothing
                found.left = [each for key in ("sent", "held", "stood") for each in review.shown(output, key)]
            tried = finished = False
    if finished and not tried:
        for each in found.last:
            each.end = "disputed"
    return found


@dataclass
class Standing:
    """What a reviewer has to say of the attempt that is delivered or handed back."""
    open: list[tuple[dict, str]] = field(default_factory=list)      # still open, each with what else is said of it
    notes: list[dict] = field(default_factory=list)
    disputed: list[dict] = field(default_factory=list)
    elsewhere: list[dict] = field(default_factory=list)             # the whole reading's faults that the ticket did not bring in


def standing(found: Record) -> Standing:
    said, disputed = Standing(), found.disputed()
    made = max((n for n, each in enumerate(found.reviews) if isinstance(each.get("findings"), list)), default=-1)
    later = found.reviews[made + 1:]
    pool = [each for output in found.reviews[max(made, 0):] for key in ("findings", "ours")
            for each in review.shown(output, key)]
    for each in pool:
        end = next((sent.end for sent in reversed(found.raised) if sent.finding == each), None)
        if not stands(each, disputed):
            said.disputed.append(each)
        elif review.is_fault(each) or each in found.left:
            said.open.append((each, review.LEFT if silenced(each, disputed) else review.UNREAD if end == "changed" else ""))
        elif not later or made < 0:
            said.notes.append(each)   # a note on code that has changed since, and was not read again, says little
    said.elsewhere = [each for each in review.shown(found.whole) if review.is_fault(each) and not each.get("ours")]
    return said


def parts(events: Iterable[Event], reasons: dict[str, str], *, bare: bool = False) -> review.Parts:
    """The pull request's paragraphs on the run's review, from the ledger: after feedback that changed nothing, the pull
    request is written again and the review it had still stands. bare gives them with no word of the tool."""
    found = record(events)
    if not found.reviews:
        return review.Parts()
    said, last, fixed = standing(found), found.reviews[-1], found.fixed()

    def under(head: str, findings: list) -> tuple[str, ...]:
        return (head, review.numbered(findings)) if findings else ()

    if "reason" in last:
        why = "." if bare else f": {reasons.get(last['reason'], 'the review did not finish')}."
        before = " An earlier version of it was." if len(found.reviews) > 1 else ""
        notes: tuple[str, ...] = (f"This change was not reviewed{why}{before}",)
    elif said.notes:
        notes = under(review.PLAIN_HEAD if bare else review.HEAD, [(each, "") for each in said.notes])
    else:
        notes = () if said.open or said.disputed or fixed else (review.NOTHING,)
    return review.Parts(
        open=under(review.PLAIN_OPEN if bare else review.OPEN,
                     [(each, f" {more}" if more else "") for each, more in said.open]),
        notes=notes, disputed=under(review.DISPUTED, [(each, "") for each in said.disputed]),
        fixed=(review.PUT_RIGHT, review.listed(fixed)) if fixed else (),
        elsewhere=under(review.ELSEWHERE, [(each, "") for each in said.elsewhere]))


def run_lines(events: Iterable[Event]) -> list[str]:
    """For the report: each finding this run sent back, with what became of it."""
    return [f"Sent back to the worker: {each.finding['file']}:{each.finding['line']} ({review.marked(each.finding)}): "
            f"{SAID[each.end]}." for each in record(events).raised]


def kinds(events: Iterable[Event]) -> list[tuple[str, str, bool]]:
    """Each finding a run sent back and the worker did not dispute: its label, its file, and whether it was put right:
    changed, and not found again by the last review."""
    found = record(events)
    still = [each for each, _ in standing(found).open] + standing(found).notes
    return [(review.label(each.finding), each.finding["file"],
             each.end == "changed" and not any(_key(other) == _key(each.finding) for other in still))
            for each in found.raised if each.end != "disputed"]


def lane_lines(ledger: Ledger, lane: str) -> list[str]:
    """For the report: what the lane's reviewers have sent back so far, by question and file, and what has been put
    right on two tickets, which is worth a rule in the project's guidelines. The owner adds a rule; no model does."""
    counts: dict[tuple[str, str], int] = {}
    fixed: dict[tuple[str, str], set[str]] = {}
    for run in ledger.runs():
        if run.lane != lane or run.ticket in NOT_TICKETS:
            continue
        for label, file, right in kinds(ledger.events(run.run_id)):
            counts[(label, file)] = counts.get((label, file), 0) + 1
            if right:
                fixed.setdefault((label, file), set()).add(run.ticket)
    if not counts:
        return []
    most = sorted(counts.items(), key=lambda each: (-each[1], each[0]))
    lines = ["Sent back on this lane so far, by kind and file: "
             + "; ".join(f"{label} in {file}, {count}" for (label, file), count in most[:SHOWN])
             + (f"; and {len(most) - SHOWN} more kinds" if len(most) > SHOWN else "") + "."]
    lines += [f"Put right on {len(on)} tickets ({', '.join(sorted(on))}): {label} in {file}. It is worth a rule in the "
              "project's guidelines." for (label, file), on in sorted(fixed.items()) if len(on) >= FIXED_TWICE]
    return lines
