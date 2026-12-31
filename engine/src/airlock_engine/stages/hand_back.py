"""Hands a run that did not pass, or that its review holds back, to a person: pushes the ticket's branch at the last commit collected and opens a
draft pull request that says why a person is needed, or finds the one already open. It never merges."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from .. import crossing, gitio, progress, raised, unfinished
from ..context import Context
from ..faults import RESPONSES, Fault
from ..graph import StageNode
from ..summary import summarise
from . import review
from .deliver import body, changes, gated, over_size, plain, ready, recorded, redacted, specification, worker_said

ENDED = {"exhausted": "every attempt was used", "stuck": "the worker made no new commit twice running"}
# A run a fault failed outside the choice: fixed words for the fault's kind, never the fault's own text.
FAILED = {"budget_spent": "the ticket's cost limit was reached",
          "over_budget": "a worker was stopped for spending past its limit",
          "review_refused": "the model declined to review this"}
UNANSWERED = ("The worker made no change in answer to the feedback: the branch is still at the commit that "
              "passed.")
UNCLEAR = ("The count fell and then stopped. Where a worker makes progress and then cannot find the fault, the "
           "specification is often unclear at the criteria that still stand: read what the worker says below about "
           "what it found unclear.")
ROSE = "The count fell and then rose: the last change undid some of what had been gained."
RED = "The last pipeline failed: {}."   # pipelines: gate; each address is one airlock makes
LATER = ("The commit on the branch {}: the table and the counts above are for an earlier commit, the last that was "
         "tested.")
# An attempt met every criterion and is held back by its review: why no round could put the findings right.
HELD = "Every criterion is met, and what the review found, at the top, is still open: {}."
HELD_WHY = {"no_attempt": "no attempt was left to put it right",
            "no_money": "too little of the cost limit was left to put it right",
            "unreviewed": "the last change was to put it right, and could not be reviewed",
            "disputed": "it was looked at and left as it was, and a high risk is for a person to settle",
            "error": "what to do about it could not be worked out"}
EARLIER = ("An earlier attempt met every criterion. It was not delivered, because what the review found in it, at the top, "
           "is still open.")
# The same, in words that name neither the tool nor the worker, and give no count of the hidden checks.
PLAIN_ENDED = {"exhausted": "every attempt was used", "stuck": "no new commit was made twice running",
               "budget_spent": "the ticket's cost limit was reached",
               "over_budget": "a run was stopped for spending past its limit",
               "review_refused": "the change could not be reviewed"}
# An attempt met every criterion, and the model declined to review it.
UNREVIEWED = ("Every criterion is met, but the model declined to review this, and nothing is delivered unreviewed. Name "
              "another reviewer model in the lane file and run the ticket again, or say what to do with `airlock "
              "feedback`.")
PLAIN_UNREVIEWED = "Every criterion is met, but the change could not be reviewed. It needs a person's review."
PLAIN_UNANSWERED = ("No change was made in answer to the feedback: the branch is still at the commit that passed.")
PLAIN_LATER = "The commit on the branch {}: the result above is for an earlier commit, the last that was tested."


# The branch ends in work that a limit cut short: what it is, what is not there, and how to go on.
NOT_FINISHED = ("The work on this branch is not finished: its worker was stopped part way. It did not say that it was done, "
                "and nobody has reviewed it.")
PLAIN_NOT_FINISHED = "The work on this branch is not finished: it was stopped part way, and nobody has reviewed it."
REST = "What had not been committed when it was stopped is the last commit, `{}`, \"Unfinished work\"."
REST_LEFT = "What is left out of it, because {}, is not on the branch."
REST_LOST = "The rest of the unfinished work could not be taken out, and is lost."
ALL_LEFT = "What the last worker had done when it was stopped is not on the branch, because {}."
ALL_LOST = "What the last worker had done when it was stopped could not be taken out of its sandbox, and is lost."
UNTESTED = "It was not tested."
CARRY_ON = ("To carry it on, run `airlock resume {} --usd N`. N is the most the ticket may spend in all: more than the ${:.2f} it "
            "has spent, and at most ${:.2f}, the lane's `hard_usd`.")
CARRY_ON_FIRST = ("To carry it on, raise `hard_usd` in the lane file above the ${:.2f} the ticket has spent, then run "
                  "`airlock resume {} --usd N`. N is the most the ticket may spend in all.")
MONEY = ("over_budget", "budget_spent")   # the endings `airlock resume --usd` carries on from
CIRCLES = "three attempts in a row brought it no further"


def _cut_short(ctx: Context, bare: bool) -> list[str]:
    """The paragraphs on work that a limit cut short, and on how a ticket that ran out of money is carried on."""
    events = ctx.ledger.events(ctx.run_id)
    kept, last = unfinished.on_branch(events), unfinished.last(events) or {}
    said: list[str] = []
    if kept is not None:
        said.append(PLAIN_NOT_FINISHED if bare else NOT_FINISHED)
        if isinstance(kept.get("unfinished"), str):
            said[-1] += " " + REST.format(kept["unfinished"][:12])
        if bare:
            pass   # why something is left out names the lane's own rules
        elif kept.get("left_out") in unfinished.LEFT_OUT:
            said[-1] += " " + REST_LEFT.format(unfinished.LEFT_OUT[kept["left_out"]])
        elif kept.get("lost"):
            said[-1] += " " + REST_LOST
        if not any(stage == "validate" and ctx.outputs[(stage, n)].get("commit") == kept["commit"]
                   for stage, n in ctx.signals):
            said[-1] += " " + UNTESTED
    elif not bare and last.get("left_out") in unfinished.LEFT_OUT:
        said.append(ALL_LEFT.format(unfinished.LEFT_OUT[last["left_out"]]))
    elif not bare and last.get("lost"):
        said.append(ALL_LOST)
    if ctx.ending in MONEY and not bare:
        spent, most = ctx.tally.settled, ctx.lane.budgets.hard()
        said.append(CARRY_ON.format(ctx.run_id, spent, most) if spent < most else CARRY_ON_FIRST.format(spent, ctx.run_id))
    return said


def _trend(counted: list[int], ending: str) -> list[str]:
    """The note on how the count moved in the round, if it says anything."""
    # A count still falling when the attempts ran out is progress cut short, not a worker that is lost.
    if not any(after < before for before, after in zip(counted, counted[1:])):
        return []
    if ending == "stuck" or counted[-1] == counted[-2]:
        return [UNCLEAR]
    return [ROSE] if counted[-1] > counted[-2] else []


def why(ending: str, signals: Mapping[tuple[str, int], str], outputs: Mapping[tuple[str, int], dict],
        starts: Sequence[int] = (1,), *, plain: bool = False, circles: str | None = None) -> list[str]:
    """The paragraphs of "Why this needs a person", in fixed words and whole numbers. starts is the first
    iteration of each round: a run given feedback has one list of counts for each round. plain gives only how
    many attempts were tested, in words that name neither the tool nor the worker. circles is what was seen of a round
    that got no further (progress.said), which ended it."""
    ended = PLAIN_ENDED.get(ending) if plain and ending in PLAIN_ENDED else _ended(ending)
    said = [f"This run did not pass: {CIRCLES if circles is not None else ended}."]
    if circles is not None:
        said.append(circles)
    totals = crossing.failing_totals(signals, outputs, max((iteration for _, iteration in signals), default=0))
    if not totals:
        return said + ["No attempt was tested: no commit that was collected built."]
    if plain:
        said.append(f"Attempts tested: {len(totals)}.")
        taken = _taken(signals)
        if taken > totals[-1][0]:
            said.append(PLAIN_LATER.format("did not build" if signals.get(("validate", taken)) == "build_failed"
                                           else "was not tested"))
        return said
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
    taken = _taken(signals)
    if taken > totals[-1][0]:
        said.append(LATER.format("did not build" if signals.get(("validate", taken)) == "build_failed"
                                 else "was not tested"))
    return said


def _taken(signals: Mapping[tuple[str, int], str]) -> int:
    """The iteration of the last commit collected, which the branch is pushed at; 0 when there was none."""
    return max((iteration for (stage, iteration), signal in signals.items()
                if stage == "collect" and signal == "new_commit"), default=0)


def _ended(ending: str) -> str:
    return ENDED.get(ending) or FAILED.get(ending) or f"a fault ended it ({ending})"


def held(ctx: Context) -> str | None:
    """Why the last tested attempt was held back by its review, when it met every criterion; else None."""
    tested = max((iteration for stage, iteration in ctx.signals if stage == "filter"), default=0)
    if ctx.ending not in ENDED or tested < ctx.rounds[-1]:
        return None
    if ctx.signals.get(("review", tested)) != "held":
        # The worker sent round after it may have committed nothing, and so disputed what it was told.
        found = raised.record(ctx.ledger.events(ctx.run_id))
        disputed, still = found.disputed(), found.open()
        left = (ctx.signals.get(("review", tested)) == "send_back" and _taken(ctx.signals) <= tested
                and still and all(raised.silenced(each, disputed) for each in still))
        return HELD_WHY["disputed"] if left else None
    return HELD_WHY.get(ctx.outputs[("review", tested)].get("why"), HELD_WHY["error"])


def _unanswered(ctx: Context) -> bool:
    """A round after feedback in which no commit was collected, on a branch whose last tested commit passed: the
    pull request still describes a commit that passes, and stays as it was."""
    if unfinished.on_branch(ctx.ledger.events(ctx.run_id)) is not None:
        return False
    if len(ctx.rounds) < 2 or any(stage == "collect" and iteration >= ctx.rounds[-1] and signal == "new_commit"
                                  for (stage, iteration), signal in ctx.signals.items()):
        return False
    found = raised.record(ctx.ledger.events(ctx.run_id))
    if found.open() or found.refused():
        return False   # nothing is ready to merge while what the review found is open, or with its review declined
    tested = [iteration for stage, iteration in ctx.signals if stage == "filter"]
    if ctx.lane.repo.pipelines == "gate" and tested and ctx.signals.get(("pipeline", max(tested))) != "passed":
        return False   # under gate a commit passes only when its pipeline did too
    return bool(tested) and ctx.signals[("filter", max(tested))] == "passed"


def _state(declined: bool, left: bool, held: bool) -> str:
    """What the pull request's title says of it, in brackets."""
    return "not reviewed" if declined else "not finished" if left else "findings open" if held else "not passing"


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
    said = redacted(ctx, worker_said(Path(kept))) if kept else ""
    listed = changes(clone, prepared["base_commit"], tip, ctx.lane)
    bare = plain(ctx.lane)
    summary = summarise(ctx.ledger.events(ctx.run_id))
    ctx.services.forge.push(clone, repo.name, branch)
    read, stopped = review.parts(ctx, bare=bare), held(ctx)
    if _unanswered(ctx):
        # Nothing was changed, and the commit on the branch passed: the pull request stays ready, as it was.
        listed = listed + over_size(ctx)

        def text(line: str | None) -> str:
            return body(ticket, ctx.run_id, verdicts, summary, said, listed, specification(worked),
                        feedback=ctx.feedback, answered=PLAIN_UNANSWERED if bare else UNANSWERED, pipeline=line,
                        read=read, plain=bare)

        return "handed_back", {**ready(ctx, clone, branch, f"{ticket.id}: {ticket.title}", text), "draft": False}
    declined = ctx.ending == "review_refused"
    made = progress.attempts(ctx.signals, ctx.outputs, ctx.rounds[-1])
    circles = progress.said(made, plain=bare) if ctx.ending == "stuck" and progress.stuck(made) else None
    left = unfinished.on_branch(ctx.ledger.events(ctx.run_id)) is not None
    if declined:
        paragraphs, listed = [PLAIN_UNREVIEWED if bare else UNREVIEWED], listed + over_size(ctx)
    elif stopped is not None:
        paragraphs, listed = [HELD.format(stopped)], listed + over_size(ctx)
    else:
        paragraphs = why(ctx.ending, ctx.signals, ctx.outputs, ctx.rounds, plain=bare, circles=circles)
        if raised.record(ctx.ledger.events(ctx.run_id)).open():
            paragraphs.append(EARLIER)
    paragraphs[1:1] = _cut_short(ctx, bare)
    if ctx.lane.repo.pipelines == "gate" and (red := gated(ctx, "failed")):
        paragraphs.insert(1, RED.format(", ".join(red)))
    text = body(ticket, ctx.run_id, verdicts, summary, said, listed, specification(worked), paragraphs, ctx.feedback,
                read=read, plain=bare)
    # GitLab reads a title that starts "Draft: " as a draft, and never gets the prefix twice.
    title = f"Draft: {ticket.id}: {ticket.title}" if bare else (
        f"[{_state(declined, left, stopped is not None or circles is not None and made[-1].step == progress.SENT_BACK)}] "
        f"{ticket.id}: {ticket.title}")
    opened = ctx.services.forge.pull_request(repo.name, branch, repo.base, title, text, draft=True)
    # What airlock asked the forge for: a notification says whether the pull request waits as a draft.
    return "handed_back", {**opened, "draft": True}
