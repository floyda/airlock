"""Hands a run that did not pass back to a person: pushes the ticket's branch at the last commit collected and opens a
draft pull request that says why a person is needed, or finds the one already open. It never merges."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from .. import crossing, gitio
from ..context import Context
from ..faults import RESPONSES, Fault
from ..graph import StageNode
from ..summary import summarise
from .deliver import body, changes, gated, ready, recorded, specification, worker_said

ENDED = {"exhausted": "every attempt was used", "stuck": "the worker made no new commit twice running"}
# A run a fault failed outside the choice: fixed words for the fault's kind, never the fault's own text.
FAILED = {"budget_spent": "the ticket's cost limit was reached",
          "over_budget": "a worker was stopped for spending past its limit"}
UNANSWERED = ("The worker made no change in answer to the feedback: the branch is still at the commit that "
              "passed.")
UNCLEAR = ("The count fell and then stopped. Where a worker makes progress and then cannot find the fault, the "
           "specification is often unclear at the criteria that still stand: read what the worker says below about "
           "what it found unclear.")
ROSE = "The count fell and then rose: the last change undid some of what had been gained."
RED = "The last pipeline failed: {}."   # pipelines: gate; the address is one airlock makes
LATER = ("The commit on the branch {}: the table and the counts above are for an earlier commit, the last that was "
         "tested.")


def _trend(counted: list[int], ending: str) -> list[str]:
    """The note on how the count moved in the round, if it says anything."""
    # A count still falling when the attempts ran out is progress cut short, not a worker that is lost.
    if not any(after < before for before, after in zip(counted, counted[1:])):
        return []
    if ending == "stuck" or counted[-1] == counted[-2]:
        return [UNCLEAR]
    return [ROSE] if counted[-1] > counted[-2] else []


def why(ending: str, signals: Mapping[tuple[str, int], str], outputs: Mapping[tuple[str, int], dict],
        starts: Sequence[int] = (1,)) -> list[str]:
    """The paragraphs of "Why this needs a person", in fixed words and whole numbers. starts is the first
    iteration of each round: a run given feedback has one list of counts for each round."""
    said = [f"This run did not pass: {_ended(ending)}."]
    totals = crossing.failing_totals(signals, outputs, max((iteration for _, iteration in signals), default=0))
    if not totals:
        return said + ["No attempt was tested: no commit that was collected built."]
    counted = [total for _, total in totals]
    # A run begun by an older airlock did not count every attempt: then no trend is given.
    if all(crossing.whole(total) for total in counted):
        if len(starts) == 1:
            said.append(f"Checks failing after each tested attempt: {', '.join(str(total) for total in counted)}.")
        ends = [*starts[1:], None]
        rounds = [[total for iteration, total in totals if start <= iteration and (end is None or iteration < end)]
                  for start, end in zip(starts, ends)]
        for number, each in enumerate(rounds, start=1) if len(starts) > 1 else ():
            said.append(f"Checks failing after each tested attempt in round {number}: "
                        f"{', '.join(str(total) for total in each)}." if each
                        else f"No attempt was tested in round {number}.")
        # The note is on the round that has just ended: an earlier round's counts were of other feedback.
        said += _trend(rounds[-1], ending)
    # The branch is pushed at the last commit collected, which may be later than the last one tested.
    taken = max((iteration for (stage, iteration), signal in signals.items()
                 if stage == "collect" and signal == "new_commit"), default=0)
    if taken > totals[-1][0]:
        said.append(LATER.format("did not build" if signals.get(("validate", taken)) == "build_failed"
                                 else "was not tested"))
    return said


def _ended(ending: str) -> str:
    return ENDED.get(ending) or FAILED.get(ending) or f"a fault ended it ({ending})"


def _unanswered(ctx: Context) -> bool:
    """A round after feedback in which no commit was collected, on a branch whose last tested commit passed: the
    pull request still describes a commit that passes, and stays as it was."""
    if len(ctx.rounds) < 2 or any(stage == "collect" and iteration >= ctx.rounds[-1] and signal == "new_commit"
                                  for (stage, iteration), signal in ctx.signals.items()):
        return False
    tested = [iteration for stage, iteration in ctx.signals if stage == "filter"]
    if ctx.lane.repo.pipelines == "gate" and tested and ctx.signals.get(("pipeline", max(tested))) != "passed":
        return False   # under gate a commit passes only when its pipeline did too
    return bool(tested) and ctx.signals[("filter", max(tested))] == "passed"


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    failed = RESPONSES.get(ctx.ending or "", None)
    if ctx.ending not in ENDED and (failed is None or failed.action != "fail"):
        raise Fault("misconfigured", "hand_back is only for a loop that ended exhausted or stuck, or a run a fault "
                                     "failed")
    ticket, prepared = ctx.ticket(), ctx.out("prepare")
    repo, branch = ctx.lane.repo, prepared["branch"]
    if branch == repo.base:
        raise Fault("misconfigured", "the ticket's branch is the base branch")
    clone = Path(prepared["clone"])
    tip = gitio.rev(clone, branch)
    if tip == prepared["base_commit"]:
        return "nothing", {}   # no commit was ever collected: there is nothing for a person to look at
    tested = [iteration for stage, iteration in ctx.outputs if stage == "filter"]
    verdicts = recorded(ctx.outputs[("filter", max(tested))]) if tested else None
    # The worker's last word, which in a stuck run is the one that says what it could not find.
    worked = ctx.outputs.get(("implement", max((i for stage, i in ctx.outputs if stage == "implement"), default=0)), {})
    kept = worked.get("summary")
    said = worker_said(Path(kept)) if kept else ""
    listed = changes(clone, prepared["base_commit"], tip, ctx.lane)
    summary = summarise(ctx.ledger.events(ctx.run_id))
    ctx.services.forge.push(clone, repo.name, branch)
    if _unanswered(ctx):
        # Nothing was changed, and the commit on the branch passed: the pull request stays ready, as it was.
        def text(line: str | None) -> str:
            return body(ticket, ctx.run_id, verdicts, summary, said, listed, specification(worked),
                        feedback=ctx.feedback, answered=UNANSWERED, pipeline=line)

        return "handed_back", {**ready(ctx, clone, branch, f"{ticket.id}: {ticket.title}", text), "draft": False}
    paragraphs = why(ctx.ending, ctx.signals, ctx.outputs, ctx.rounds)
    if ctx.lane.repo.pipelines == "gate" and (red := gated(ctx, "failed", RED)) is not None:
        paragraphs.insert(1, red)
    text = body(ticket, ctx.run_id, verdicts, summary, said, listed, specification(worked), paragraphs, ctx.feedback)
    made = ctx.services.forge.pull_request(repo.name, branch, repo.base, f"[not passing] {ticket.id}: {ticket.title}",
                                           text, draft=True)
    # What airlock asked the forge for: a notification says whether the pull request waits as a draft.
    return "handed_back", {**made, "draft": True}
