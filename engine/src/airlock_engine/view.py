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

from . import prices
from .faults import REFUSED, RESPONSES
from .graph import Choice, Fail, Loop, StageNode, Together
from .ledger import Chain, Event
from .summary import judge_line, lessons_short, summarise

SCHEMA = 1   # added fields keep it; a changed meaning raises it
KINDS = ("run_started", "attempt", "run_ended", "run_refused", "agreement_handed_back", "limit_near", "burn_rate", "follow_waiting", "follow_ended")
# What a follower (follow.py) may wait for, and why it ends: fixed words, each a promise as the fields are.
FOLLOW_WAITS = ("merge", "meter_day", "usage_limit")
FOLLOW_ENDS = ("handed_back", "failed", "stopped", "no_ticket_waiting", "waited_too_long", "asked_to_stop",
               "forge_unreachable")
TITLE = 120  # the most of a ticket's title that is sent

_COMMON = frozenset({"schema", "kind", "run_id", "seq", "at", "ticket", "lane", "round", "title",
                     "ledger_head"})
FIELDS: dict[str, frozenset[str]] = {
    "run_started": _COMMON | {"resumed"},
    "attempt": _COMMON | {"iteration", "outcome", "criteria_met", "criteria_total", "failing_all"},
    "run_ended": _COMMON | {"result", "reason", "stage", "signal", "fail", "pull_request", "pipeline", "iterations",
                            "rounds", "wall_s", "cost_usd", "sabotage"},
    # Before anything starts: no ledger event, so no seq, no round and no link.
    "run_refused": (_COMMON - {"seq", "round", "ledger_head"}) | {"command", "reason", "held_by", "problems"},
    # An agreement run's comparison did not agree: its counts only, never a case, an answer or the report's path.
    "agreement_handed_back": _COMMON | {"cases", "disagreed", "undecided"},
    # A run that has spent most of its limit; raised says that the lane's auto_raise has put it up to most_usd. For an
    # agreement run, how many cases are still to be agreed, never which.
    "limit_near": _COMMON | {"spent_usd", "limit_usd", "most_usd", "cases_left", "raised", "allow"},
    # All lanes together spend faster than the owner's figure: how fast, and each run with its attempt and whether that
    # brought it further, null where it is not known. Nothing is stopped for it.
    "burn_rate": _COMMON | {"usd_per_hour", "limit_usd_per_hour", "runs"},
    # A follower between runs: no ledger event, so no seq, no round and no link. run_id is the run waited on, or the last made.
    "follow_waiting": (_COMMON - {"seq", "round", "ledger_head"}) | {"waiting_for", "pull_request"},
    "follow_ended": (_COMMON - {"seq", "round", "ledger_head"}) | {"reason"},
}

# A stage's finish that is an attempt, and what it is called.
_ATTEMPTS = {("filter", None): "tested", ("validate", "build_failed"): "build_failed",
             ("assemble", "build_failed"): "build_failed", ("collect", "no_commit"): "no_commit",
             ("pipeline", "failed"): "pipeline_red"}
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
            "title": plain_title(facts.title), "ledger_head": event.link}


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


def limit_near(facts: RunFacts, event: Event, events: list[Event]) -> dict:
    """A run has spent most of its limit: the figures, and the line that allows more while it runs, unless the lane's
    auto_raise has just allowed all it may have."""
    body = event.body
    raised = body.get("raised") is True
    return {**_common("limit_near", facts, event, events), "spent_usd": _number(body.get("spent_usd")),
            "limit_usd": _number(body.get("limit_usd")), "most_usd": _number(body.get("most_usd")),
            "cases_left": _whole(body.get("cases_left")), "raised": raised,
            "allow": None if raised else f"airlock allow {facts.run_id} --usd N"}


def burn_rate(facts: RunFacts, event: Event, events: list[Event]) -> dict:
    """All lanes together are spending faster than the owner's figure. Told by one run that was at work, of them all."""
    body = event.body
    listed = body.get("runs") if isinstance(body.get("runs"), list) else []
    return {**_common("burn_rate", facts, event, events), "usd_per_hour": _number(body.get("usd_per_hour")),
            "limit_usd_per_hour": _number(body.get("limit_usd_per_hour")),
            "runs": [{"run": _plain_name(each.get("run")), "usd_per_hour": _number(each.get("usd_per_hour")),
                      "attempt": _whole(each.get("attempt")),
                      "further": each.get("further") if isinstance(each.get("further"), bool) else None}
                     for each in listed if isinstance(each, dict)]}


def _reason(body: dict) -> dict:
    """graph_result's fixed code as the notification's reason, with what goes beside it. Never its free text."""
    code = body.get("code")
    said = {"reason": "other", "stage": None, "signal": None, "fail": None}
    if code is None and body.get("result") == "passed":
        said["reason"] = ""     # a pass recorded before code was kept: a pass has no reason, whatever the ledger's age
    elif code == "" or (isinstance(code, str) and code in RESPONSES):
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


def _vouched_pull(found: dict | None, pull_ok: Callable[[str], bool]) -> dict | None:
    if found is None:
        return None
    url = found["url"]
    return {**found, "url": url if _https(url) and pull_ok(url) else None}


def ended(facts: RunFacts, event: Event, events: list[Event], *,
          pipeline_ok: Callable[[str], bool] = lambda url: False,
          pull_ok: Callable[[str], bool] = lambda url: False) -> dict:
    """After graph_result. pipeline_ok says whether an address is one the lane's forge makes, and pull_ok whether one
    is the forge's own address for a pull request of the lane's project: no other address is sent. A pull request
    whose address is not vouched for is still sent, with its address null, as the export gives it."""
    pipelines = [each.body.get("url") for each in events if each.kind == "pipeline" and each.seq < event.seq]
    pipeline = pipelines[-1] if pipelines and isinstance(pipelines[-1], str) and pipeline_ok(pipelines[-1]) else None
    summary = summarise([each for each in events if each.seq <= event.seq])
    result = event.body.get("result")
    return {**_common("run_ended", facts, event, events),
            "result": result if result in ("passed", "failed", "stopped") else None, **_reason(event.body),
            "pull_request": _vouched_pull(_pull_request([each for each in events if each.seq < event.seq]), pull_ok),
            "pipeline": pipeline,
            "iterations": summary.iterations, "rounds": summary.round, "wall_s": round(summary.duration_s, 1),
            "cost_usd": round(summary.cost_usd, 6),
            # Each criterion a saboteur tried, on a lane with sabotage: never its diff or a hidden test's name.
            "sabotage": [{"criterion": each["id"], "result": each["result"],
                          "failing": each.get("failing") if isinstance(each.get("failing"), int) else None,
                          "checks": each.get("checks") if isinstance(each.get("checks"), int) else None}
                         for each in summary.sabotage] if summary.sabotage is not None else None}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def refused(command: str, code: str, *, lane: str | None, run_id: str | None = None, ticket: str | None = None,
            title: str | None = None, held_by: str | None = None, problems: int | None = None,
            at: Callable[[], str] = _now) -> dict:
    """A refusal by run, resume or feedback before anything started. code is the refusal's fixed code; its words,
    which hold paths and figures, are never given here."""
    return {"schema": SCHEMA, "kind": "run_refused", "run_id": run_id, "at": at(), "ticket": ticket, "lane": lane,
            "title": plain_title(title), "command": command, "reason": code, "held_by": held_by, "problems": problems}


def pull_url(events: list[Event], pull_ok: Callable[[str], bool]) -> str | None:
    """The run's latest pull request's address, when it is the forge's own for one of the project."""
    found = _vouched_pull(_pull_request(events), pull_ok)
    return found["url"] if found is not None else None


def follow_waiting(waiting_for: str, *, lane: str | None, run_id: str | None, ticket: str | None,
                   title: str | None = None, pull_request: str | None = None, at: Callable[[], str] = _now) -> dict:
    """A follower has begun to wait: for a pull request to be merged or closed, or for a limit to pass."""
    assert waiting_for in FOLLOW_WAITS, waiting_for
    return {"schema": SCHEMA, "kind": "follow_waiting", "run_id": run_id, "at": at(), "ticket": ticket, "lane": lane,
            "title": plain_title(title), "waiting_for": waiting_for, "pull_request": pull_request}


def follow_ended(reason: str, *, lane: str | None, run_id: str | None, ticket: str | None, title: str | None = None,
                 at: Callable[[], str] = _now) -> dict:
    """A follower has ended, and why, in one fixed word."""
    assert reason in FOLLOW_ENDS, reason
    return {"schema": SCHEMA, "kind": "follow_ended", "run_id": run_id, "at": at(), "ticket": ticket, "lane": lane,
            "title": plain_title(title), "reason": reason}


def following(lane: str, said: object, stop: str) -> dict:
    """What the dashboard shows of a lane being followed, from the follower's own status file: each value only as the
    plain name, fixed word or https address it should be. `stop` is the line that stops it, for the owner to paste."""
    said = said if isinstance(said, dict) else {}
    waiting = said.get("waiting_for")
    since = said.get("since")
    return {"lane": lane, "run": _plain_name(said.get("run_id")),
            "waiting_for": waiting if waiting in FOLLOW_WAITS else None, "pull_request": _https(said.get("pull_request")),
            "since": plain_title(since) if isinstance(since, str) else None, "stop": stop}


def burning(said: object) -> dict | None:
    """The meter's burn rate as the dashboard shows it: two figures, and no run's key to the meter."""
    if not isinstance(said, dict) or (rate := _number(said.get("usd_per_hour"))) is None:
        return None
    return {"usd_per_hour": rate, "limit_usd_per_hour": _number(said.get("limit"))}


def spent_today(said: object) -> dict | None:
    """The meter's day as the dashboard shows it: what every lane together has spent, and the daily limit, if any."""
    if not isinstance(said, dict) or (usd := _number(said.get("today_usd"))) is None:
        return None
    return {"usd": round(usd, 4), "limit_usd": _number(said.get("daily_usd"))}


def working(events: list[Event]) -> list[dict]:
    """Each stage at work now, with its model calls so far: when each was made and what it comes to, as an export's
    model_call items have it."""
    made: dict[tuple, dict] = {}
    for event in events:
        if event.kind in ("run_started", "graph_result", "run_closed"):
            made = {}
            continue
        if event.kind not in ("stage_started", "stage_finished", "model_call"):
            continue
        stage, iteration = _plain_name(event.body.get("stage")), _int(event.body.get("iteration"))
        if event.kind == "stage_started":
            made[stage, iteration] = {"stage": stage, "iteration": iteration, "started": event.seq, "calls": []}
        elif event.kind == "stage_finished":
            made.pop((stage, iteration), None)
        elif (stage, iteration) in made and stage is not None and _CALLERS.fullmatch(stage):
            made[stage, iteration]["calls"].append([event.at, _call_usd(event.body)])
    return list(made.values())


def sample(kind: str, lane: str) -> dict:
    """A made-up event of the kind, with every field a real one has, for `airlock notify --test`."""
    facts = RunFacts(run_id="test", ticket="TEST-1", lane=lane, title="A made-up ticket to test the receiver")
    at = _now()
    link = "sha256:" + "0" * 64
    first = Event(1, at, "run_started", {"resumed": False}, link)
    if kind == "run_started":
        made = started(facts, first, [first])
    elif kind == "attempt":
        tested = Event(2, at, "stage_finished", {"stage": "filter", "iteration": 1, "signal": "not_passed", "output": {
            "verdicts": [{"verdict": "met"}, {"verdict": "not met"}], "failing_all": 3}}, link)
        made = attempt(facts, tested, [first, tested])
    elif kind == "run_ended":
        opened = Event(2, at, "stage_finished", {"stage": "hand_back", "iteration": 0, "signal": "handed_back",
                                                 "output": {"url": "https://example.invalid/pull/1", "draft": True}})
        result = Event(3, at, "graph_result", {"result": "failed", "code": "graph", "fail": "attempts_exhausted"}, link)
        made = ended(facts, result, [first, opened, result], pull_ok=lambda url: True)
    elif kind == "agreement_handed_back":
        facts = RunFacts(run_id="test", ticket="chunk-01", lane=lane, title=None)
        compared = Event(2, at, "stage_finished", {"stage": "compare", "iteration": 1, "signal": "not_agreed",
                                                   "output": {"cases": 8, "disagreed": 2, "undecided": 1}}, link)
        made = handed_back(facts, compared, [first, compared])
    elif kind == "limit_near":
        facts = RunFacts(run_id="test", ticket="chunk-01", lane=lane, title=None)
        near = Event(2, at, "limit_near", {"spent_usd": 4.02, "limit_usd": 5.0, "most_usd": 7.5, "cases_left": 137}, link)
        made = limit_near(facts, near, [first, near])
    elif kind == "burn_rate":
        fast = Event(2, at, "burn_rate", {"usd_per_hour": 41.5, "limit_usd_per_hour": 40.0, "runs": [
            {"run": "TEST-1-1", "usd_per_hour": 41.5, "attempt": 2, "further": True}]}, link)
        made = burn_rate(facts, fast, [first, fast])
    elif kind == "run_refused":
        made = refused("run", "lane_held", lane=lane, ticket=facts.ticket, title=facts.title, held_by="TEST-0-1",
                       run_id=facts.run_id)
    elif kind == "follow_waiting":
        made = follow_waiting("merge", lane=lane, run_id=facts.run_id, ticket=facts.ticket, title=facts.title,
                              pull_request="https://example.invalid/pull/1")
    elif kind == "follow_ended":
        made = follow_ended("no_ticket_waiting", lane=lane, run_id=facts.run_id, ticket=facts.ticket, title=facts.title)
    else:
        raise ValueError(f"there is no kind {kind}")
    return {**made, "test": True}


# ---------------------------------------------------------------------------------------------------------------------
# Exports: a run's whole story, for the replay page. A wider set than a notification's: an export also carries the
# owner's own text (the ticket's body, the feedback) and the worker's closing summary, all three already in the pull
# request. It never holds hidden-test material: no scenario, scorecard, build log, harness log, checker output, fault
# detail, a stage's own reason or a pipeline job's log. Every field is named in EXPORT_FIELDS.

EXPORT_SCHEMA = 1   # added fields keep it; a changed meaning raises it
BODY = 16_000       # the most of the ticket's body, a feedback text or a summary that is kept
SAID = 2_000        # the most of what the worker says or thinks in one go
INPUT = 400         # the most of a tool call's main input, or of a failed call's words
JOB = 120           # the most of a pipeline job's name or stage

_ITEM = frozenset({"kind", "seq", "at"})
EXPORT_FIELDS: dict[str, frozenset[str]] = {
    "export": frozenset({"schema", "source", "run", "graph", "budgets", "limits", "items", "totals", "ledger"}),
    # What may stop or hold back the run besides its budgets: numbers and fixed words of the run's own record and of its
    # lane. `stages` is each model stage's own cap in dollars, by the stage's name.
    "limits": frozenset({"ticket_usd", "cap", "auto_raise", "near", "no_further", "stages", "tries", "wait_minutes",
                         "reruns", "file_lines", "added_lines"}),
    # the ledger's hash chain when this was made: whether it was intact, how many links and the last one's hash.
    # Never the break's words, which can name another run.
    "ledger": frozenset({"intact", "links", "head"}),
    "run": frozenset({"id", "ticket", "title", "body", "lane", "forge", "branch", "pull_request", "result", "reason",
                      "stage", "signal", "fail", "readers", "models", "also_met", "carried", "carried_from",
                      "left_out", "by_person", "without_ci", "judged", "kind", "unproved", "suspect",
                      # which lessons the workers were given: the start of the text's hash, never its words
                      "lessons",
                      # of a ticket ended for getting no further: what was seen of its attempts, in airlock's words
                      "no_further"}),
    "totals": frozenset({"wall_s", "cost_usd", "iterations", "rounds"}),
    "run_started": _ITEM | {"round", "resumed",
                            # a pool's: the chunks it takes, in order, by the chunks' own names
                            "chunks"},
    "feedback": _ITEM | {"round", "text", "carried_on"},
    "stage_started": _ITEM | {"stage", "iteration", "mode"},
    "sandbox_started": _ITEM | {"role"},
    # A model call: that it happened, in which stage, and what it comes to at list prices, as far as airlock saw it begin
    # (its output is not in it, so a stage's calls come to a little less than the stage cost). Never its tokens.
    "model_call": _ITEM | {"stage", "iteration", "usd"},
    # A limit that went up: the run's own, by the owner or by the lane's auto_raise, or one stage's cap.
    "limit_raised": _ITEM | {"stage", "iteration", "from_usd", "usd", "by"},
    # What became of the work of a worker that a limit stopped, in one of airlock's own lines.
    "work_kept": _ITEM | {"text"},
    # An attempt whose verdict is in: whether it brought the ticket further, and how many in a row did not.
    "attempt_judged": _ITEM | {"iteration", "further", "without"},
    "action": _ITEM | {"stage", "iteration", "tool", "text"},
    "stage_finished": _ITEM | {"stage", "iteration", "signal", "ended_by", "duration_s", "cost_usd", "verdicts",
                               "failing_all", "pipeline", "state", "url", "jobs", "pull_request",
                               # on GitHub, the pipeline stage's workflow runs: each one's id, address and whether red
                               "runs",
                               # an agreement run's: a reader's counts, and the comparison's. Never a case or answer.
                               "reader", "model", "turns", "tool_calls", "cases", "taken", "missing", "disagreed",
                               "undecided",
                               # the scenarios stage's: how many scenarios it wrote and removed. Never one of them.
                               "written", "removed",
                               # the case writer's: how many cases it wrote, and the ids of the criteria that still
                               # have too few. Never a case.
                               "few",
                               # the explainer's: how many cases it was given and left out, whether it wrote a report,
                               # and if not, why, in one fixed word. Never a word of the report, which stays on the host.
                               "explained", "left_out", "unexplained",
                               # the checker's: how many cases it listed and carried, or why every case was read, in
                               # one fixed word. Never a case or the change.
                               "touched", "carried", "whole",
                               # the comparison's recheck sample and second look, as counts, and in a pool each
                               # chunk's own counts by the chunk's name; a pool's checker names its chunk.
                               "sampled", "differed", "relooked", "split_again", "chunks", "chunk",
                               # whether a chunk was handed back because a reader's model declined.
                               "declined",
                               # the sabotage stage's: each criterion tried, caught, escaped or void, with counts.
                               # Never a diff, a hidden test's name or what a saboteur said.
                               "tried",
                               # the drafter of lessons': how many it suggested, or why none, in one fixed word.
                               # Never a lesson or what has kept happening.
                               "suggested", "undrafted",
                               # the size limit's: how many of the change's files are over it, and the limit. Never a
                               # path. And the reviewers': how many findings and how many of them went back to the
                               # worker, or why none, in one fixed word. Never a
                               # word of a finding, which stays on the host and in the pull request.
                               "over", "limit", "findings", "unreviewed", "sent_back"},
    "summary": _ITEM | {"stage", "iteration", "text"},
    "fault": _ITEM | {"stage", "iteration", "fault", "response"},
    "iteration_restarted": _ITEM | {"iteration", "fault"},
    # A dropped connection: the engine waiting for the model's host, and the host answering again. Times and numbers.
    "network_waiting": _ITEM | {"stage", "iteration", "wait_minutes"},
    "network_back": _ITEM | {"stage", "iteration", "waited_s"},
    "repo_refused": _ITEM,
    # A pipeline airlock started (GitLab) or a workflow run it first saw (GitHub), and each change of its state
    # while the stage waits: airlock's own words from a fixed list, never the forge's text.
    "pipeline_started": _ITEM | {"iteration", "pipeline", "run", "workflow", "url"},
    "pipeline_state": _ITEM | {"iteration", "pipeline", "run", "state"},
    "pipeline": _ITEM | {"url"},
    "result": _ITEM | {"result", "reason", "stage", "signal", "fail"},
    "run_closed": _ITEM,
    "size": _ITEM | {"text"},
}
_BUDGETS = ("iterations", "ticket_usd", "hard_usd", "stage_minutes", "pipeline_minutes")
_ROLES = ("worker", "build", "test", "reader", "writer", "checker", "explainer", "saboteur", "drafter", "reviewer")


@dataclass(frozen=True)
class Sources:
    """What an export reads besides the events, each given by the caller so that this module reads no file.
    actions(seq) and summary(seq) are for the worker stage whose stage_started has that seq; feedback(round) is the
    owner's text for that round; vouched(url) says whether the lane's forge makes a pipeline's address, and
    vouched_pull(url) whether it is the forge's own address for a pull request of the lane's project."""
    actions: Callable[[int], list] = lambda seq: []
    summary: Callable[[int], str | None] = lambda seq: None
    feedback: Callable[[int], str | None] = lambda round_: None
    vouched: Callable[[str], bool] = lambda url: False
    vouched_pull: Callable[[str], bool] = lambda url: False
    size: str | None = None


def plain_text(text: object, limit: int = BODY) -> str | None:
    """Text a person wrote, kept as lines: a line or paragraph separator becomes a newline, any other space a space,
    and every control, format or unassigned character but newline and tab is dropped. At most limit characters."""
    if not isinstance(text, str):
        return None
    kept = []
    for char in text.replace("\r\n", "\n"):
        kind = unicodedata.category(char)
        if char in "\n\t" or not kind.startswith(("C", "Z")):
            kept.append(char)
        elif kind in ("Zl", "Zp"):
            kept.append("\n")
        elif kind == "Zs":
            kept.append(" ")
    return "".join(kept).strip()[:limit]


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _https(value: object) -> str | None:
    """An address shown as a link only when it is plainly https and holds no space or control character."""
    if isinstance(value, str) and value.startswith("https://") and len(value) <= 2048 and \
            all(char.isprintable() and not char.isspace() for char in value):
        return value
    return None


def _item(kind: str, event: Event, **fields) -> dict:
    made = {"kind": kind, "seq": event.seq, "at": event.at, **fields}
    assert set(made) <= EXPORT_FIELDS[kind], (kind, set(made) - EXPORT_FIELDS[kind])
    return made


def _verdicts(output: dict) -> list[dict] | None:
    verdicts = output.get("verdicts")
    if not isinstance(verdicts, list):
        return None
    return [{"criterion": _plain_name(each.get("id")), "met": each.get("verdict") == "met",
             "failing": _int(each.get("failing")), "checks": _int(each.get("checks")),
             "carried": each.get("carried") is True}
            for each in verdicts if isinstance(each, dict)]


def _chunks(output: dict) -> dict[str, dict] | None:
    """A pool's comparison, chunk by chunk: each chunk's signal and counts, by the chunk's own name. Never a case."""
    chunks = output.get("chunks")
    if not isinstance(chunks, dict):
        return None
    return {name: {"signal": _plain_name(state.get("signal")), "cases": _int(state.get("cases")),
                   "disagreed": _int(state.get("disagreed")), "undecided": _int(state.get("undecided")),
                   "relooked": _int(state.get("relooked")), "split_again": _int(state.get("split_again")),
                   **({"declined": True} if state.get("reason") == REFUSED else {})}
            for name, state in sorted(chunks.items()) if _plain_name(name) == name and isinstance(state, dict)}


def _tried(output: dict) -> list[dict] | None:
    """Each criterion a saboteur tried: its id, caught, escaped or void, how many of its hidden tests failed of how
    many, and for a void one why, in one fixed word, with the model's name when it declined."""
    tried = output.get("tried")
    if not isinstance(tried, list):
        return None
    return [{"criterion": _plain_name(each.get("id")),
             "result": each.get("result") if each.get("result") in ("caught", "escaped", "void") else None,
             "failing": _int(each.get("failing")), "checks": _int(each.get("checks")),
             "reason": _plain_name(each.get("reason")),
             **({"model": _plain_name(each.get("model"))} if each.get("reason") == REFUSED else {})}
            for each in tried if isinstance(each, dict)]


def _jobs(output: dict) -> list[dict] | None:
    jobs = output.get("jobs")
    if not isinstance(jobs, list):
        return None
    return [{"name": _job_text(each.get("name")), "stage": _job_text(each.get("stage")),
             **({"step": _job_text(each.get("step"))} if "step" in each else {})}
            for each in jobs if isinstance(each, dict)]


def _job_text(value: object) -> str | None:
    """A job's, step's or workflow's name as the project's own configuration gives it: one plain line, cut short."""
    return plain_title(value)[:JOB] if isinstance(value, str) else None


# The words a pipeline's or workflow run's state is kept in: airlock's own, as the forge adapters give them.
PIPELINE_STATES = frozenset({"queued", "running", "success", "failed", "canceled", "cancelled", "skipped",
                             "action_required", "startup_failure", "stale"})


def _state(value: object) -> str | None:
    return value if isinstance(value, str) and value in PIPELINE_STATES else None


def _runs(output: dict, sources: "Sources") -> list[dict] | None:
    """On GitHub, the workflow runs the pipeline stage judged: each one's id, its address when the forge vouches for
    it, and whether it was red."""
    runs, urls, red = output.get("runs"), output.get("urls"), output.get("red")
    if not isinstance(runs, list):
        return None
    urls = urls if isinstance(urls, list) and len(urls) == len(runs) else [None] * len(runs)
    red = set(each for each in red if isinstance(each, str)) if isinstance(red, list) else set()
    return [{"run": _int(number), "url": _vouched(url, sources), "red": url in red if isinstance(url, str) else None}
            for number, url in zip(runs, urls)]


def _vouched(url: object, sources: "Sources") -> str | None:
    return url if isinstance(url, str) and _https(url) and sources.vouched(url) else None


def _finished(event: Event, sources: Sources) -> dict:
    body = event.body
    output = body.get("output") if isinstance(body.get("output"), dict) else {}
    stage = _plain_name(body.get("stage"))
    fields = {"stage": stage, "iteration": _int(body.get("iteration")), "signal": _plain_name(body.get("signal")),
              "ended_by": _plain_name(body.get("ended_by")), "duration_s": _number(body.get("duration_s")),
              "cost_usd": _number(body.get("cost_usd"))}
    if stage == "filter":
        fields.update(verdicts=_verdicts(output), failing_all=_int(output.get("failing_all")))
    elif stage == "pipeline":
        url = output.get("url")
        fields.update(pipeline=_int(output.get("pipeline")), state=_state(output.get("state")),
                      url=_vouched(url, sources), jobs=_jobs(output), runs=_runs(output, sources))
    elif stage is not None and re.fullmatch(r"read-[1-9][0-9]*", stage):
        fields.update(reader=_int(output.get("reader")), model=_plain_name(output.get("model")),
                      turns=_whole(output.get("turns")), tool_calls=_whole(output.get("tool_calls")),
                      cases=_int(output.get("cases")), taken=_int(output.get("taken")),
                      missing=_int(output.get("missing")))
    elif stage == "compare":
        fields.update(cases=_int(output.get("cases")), disagreed=_int(output.get("disagreed")),
                      undecided=_int(output.get("undecided")), sampled=_int(output.get("sampled")),
                      differed=_int(output.get("differed")), relooked=_int(output.get("relooked")),
                      split_again=_int(output.get("split_again")), chunks=_chunks(output),
                      declined=output.get("reason") == REFUSED or any(
                          isinstance(each, dict) and each.get("reason") == REFUSED
                          for each in (output.get("chunks") or {}).values()))
    elif stage == "sabotage":
        fields.update(tried=_tried(output))
    elif stage == "draft_lessons":
        from .stages.draft_lessons import REASONS as UNDRAFTED   # here: the stage's module is heavy
        reason = output.get("reason")
        fields.update(suggested=_int(output.get("suggested")),
                      undrafted=reason if isinstance(reason, str) and reason in UNDRAFTED else None)
    elif stage == "size":
        files = output.get("files")
        fields.update(over=len(files) if isinstance(files, list) else None, limit=_int(output.get("limit")))
    elif stage in ("review", "review_whole"):
        from . import review   # here: it goes by the lane file, which goes by this module
        from .stages.review import REASONS as UNREVIEWED   # here: the stage's module is heavy
        reason = output.get("reason")
        fields.update(findings=len(review.shown(output)) if isinstance(output.get("findings"), list) else None,
                      unreviewed=reason if isinstance(reason, str) and reason in UNREVIEWED else None,
                      sent_back=len(review.shown(output, "sent")))
    elif stage == "scenarios":
        fields.update(written=_int(output.get("written")), removed=_int(output.get("removed")))
    elif stage == "write_cases":
        few = output.get("few")
        fields.update(written=_int(output.get("written")),
                      few=[name for each in few if (name := _plain_name(each))] if isinstance(few, list) else None)
    elif stage == "explain":
        from .stages.explain import REASONS   # here: the stage's module is heavy, and this one is read by the page
        reason = output.get("reason")
        fields.update(cases=_int(output.get("cases")), left_out=_int(output.get("left_out")),
                      explained=output.get("explained") if isinstance(output.get("explained"), bool) else None,
                      unexplained=reason if isinstance(reason, str) and reason in REASONS else None)
    elif stage is not None and re.fullmatch(r"recheck(-[1-9][0-9]*)?", stage):   # a pool's checkers: recheck-<n>
        from .stages.recheck import REASONS as WHOLE   # here: the stage's module is heavy
        reason = output.get("reason")
        fields.update(cases=_int(output.get("cases")), touched=_int(output.get("touched")),
                      carried=_int(output.get("carried")), chunk=_plain_name(output.get("chunk")),
                      whole=reason if isinstance(reason, str) and reason in WHOLE else None)
    elif stage in ("deliver", "hand_back") and isinstance(output.get("url"), str):
        draft = output.get("draft")
        url = output["url"]
        fields.update(pull_request={"url": url if _https(url) and sources.vouched_pull(url) else None,
                                    "draft": draft if isinstance(draft, bool) else None})
    return _item("stage_finished", event, **fields)


def _call_usd(body: dict) -> float:
    """What a model call comes to at list prices, from the tokens it was given. Its output is left out: when a call is
    recorded its output has only begun."""
    return round(prices.cost(body.get("model"), **{key: _whole(body.get(key)) or 0 for key in (
        "input", "cache_read", "cache_write", "cache_write_1h", "searches")}), 6)


_CALLERS = re.compile(r"(read|recheck|pack)-[1-9][0-9]*|recheck|explain|write_cases|implement|sabotage|review|"
                      r"review_whole|draft_lessons")


def _judged(event: Event, whole: list[Event], iteration: int | None = None) -> list[dict]:
    """The attempt that had just ended when `event` came, once its verdict is in: the one before `iteration`, which now
    begins, or with none the last one begun. Told once, though an attempt can begin again after a fault."""
    from . import progress   # here: it goes by the reviews, which go by the lane file, which goes by this module
    before = [each for each in whole if each.seq < event.seq]
    begun = [_int(each.body.get("iteration")) for each in before
             if each.kind == "stage_started" and each.body.get("stage") == "implement"]
    if not begun or iteration in begun:
        return []
    made = progress.judged(before)
    if not made or made[-1].iteration != (begun[-1] if iteration is None else iteration - 1):
        return []
    return [_item("attempt_judged", event, iteration=made[-1].iteration, further=made[-1].progress,
                  without=progress.in_a_row(made))]


def _items(events: list[Event], sources: Sources, *, agreement: bool = False, whole: list[Event] | None = None
           ) -> list[dict]:
    """The run's items in ledger order. On an agreement run a reader's actions and summary are never read: a reader
    is handed the cases and writes the answers, so what it did or said can hold either. That a reader called its
    model is kept instead, as a sign that it is at work: the call's stage and its price, and nothing of what was asked
    or said. `whole` is the whole run's events when these are only a part of it."""
    whole = events if whole is None else whole
    items: list[dict] = []
    worker: dict | None = None   # the worker stage now running: its stage_started seq, stage and iteration
    for event in events:
        body = event.body
        if event.kind == "run_started":
            items.append(_item("run_started", event, round=_int(body.get("round")) or 1,
                               resumed=body.get("resumed") is True,
                               **({"chunks": chunks} if (chunks := _ids(body.get("chunks"))) else {})))
        elif event.kind == "feedback":
            items.append(_item("feedback", event, round=_int(body.get("round")), carried_on=body.get("carried_on") is True,
                               text=plain_text(sources.feedback(_int(body.get("round")) or 0))))
        elif event.kind == "stage_started":
            stage, iteration = _plain_name(body.get("stage")), _int(body.get("iteration"))
            if stage == "implement" and iteration is not None and not agreement:
                items += _judged(event, whole, iteration)
            items.append(_item("stage_started", event, stage=stage, iteration=iteration,
                               mode=_plain_name(body.get("mode"))))
            if body.get("trajectory") and not agreement:
                worker = {"seq": event.seq, "stage": stage, "iteration": iteration}
                for each in sources.actions(event.seq):
                    # What the worker said or thought keeps its lines; a tool's input or a failure is shorter.
                    limit = SAID if each.tool in ("says", "thinks") else INPUT
                    items.append({"kind": "action", "seq": event.seq, "at": each.at, "stage": stage,
                                  "iteration": iteration, "tool": plain_title(each.tool)[:24],
                                  "text": plain_text(each.text, limit) or ""})
        elif event.kind == "model_call":
            stage = _plain_name(body.get("stage"))
            if stage is not None and _CALLERS.fullmatch(stage):
                items.append(_item("model_call", event, stage=stage, iteration=_int(body.get("iteration")),
                                   usd=_call_usd(body)))
        elif event.kind == "allowed":
            items.append(_item("limit_raised", event, stage=None, iteration=None, from_usd=_number(body.get("from_usd")),
                               usd=_number(body.get("usd")), by="auto_raise" if body.get("by") == "auto_raise" else "owner"))
        elif event.kind == "cap_raised":
            items.append(_item("limit_raised", event, stage=_plain_name(body.get("stage")),
                               iteration=_int(body.get("iteration")), from_usd=_number(body.get("from_usd")),
                               usd=_number(body.get("usd")), by="auto_raise"))
        elif event.kind == "work_kept":
            from . import unfinished   # here: it goes by the sandboxes
            items.append(_item("work_kept", event, text=plain_title(unfinished.line(body))))
        elif event.kind == "sandbox_started":
            role = body.get("role")
            items.append(_item("sandbox_started", event, role=role if role in _ROLES else None))
        elif event.kind == "stage_finished":
            items.append(_finished(event, sources))
            if worker is not None and body.get("stage") == worker["stage"] and body.get("signal") is not None:
                said = plain_text(sources.summary(worker["seq"]))
                if said:
                    items.append(_item("summary", event, stage=worker["stage"], iteration=worker["iteration"],
                                       text=said))
                worker = None
        elif event.kind == "fault":
            kind = body.get("kind")
            items.append(_item("fault", event, stage=_plain_name(body.get("stage")),
                               iteration=_int(body.get("iteration")),
                               fault=kind if isinstance(kind, str) and kind in RESPONSES else "other",
                               response=_plain_name(body.get("response"))))
        elif event.kind == "iteration_restarted":
            reason = body.get("reason")
            items.append(_item("iteration_restarted", event, iteration=_int(body.get("iteration")),
                               fault=reason if isinstance(reason, str) and reason in RESPONSES else "other"))
        elif event.kind == "network_waiting":
            items.append(_item("network_waiting", event, stage=_plain_name(body.get("stage")),
                               iteration=_int(body.get("iteration")), wait_minutes=_int(body.get("wait_minutes"))))
        elif event.kind == "network_back":
            items.append(_item("network_back", event, stage=_plain_name(body.get("stage")),
                               iteration=_int(body.get("iteration")), waited_s=_number(body.get("waited_s"))))
        elif event.kind == "repo_refused":
            items.append(_item("repo_refused", event))
        elif event.kind == "pipeline_started":
            items.append(_item("pipeline_started", event, iteration=_int(body.get("iteration")),
                               pipeline=_int(body.get("pipeline")), run=_int(body.get("run")),
                               workflow=_job_text(body.get("workflow")), url=_vouched(body.get("url"), sources)))
        elif event.kind == "pipeline_state":
            items.append(_item("pipeline_state", event, iteration=_int(body.get("iteration")),
                               pipeline=_int(body.get("pipeline")), run=_int(body.get("run")),
                               state=_state(body.get("state"))))
        elif event.kind == "pipeline":
            url = body.get("url")
            items.append(_item("pipeline", event,
                               url=url if isinstance(url, str) and _https(url) and sources.vouched(url) else None))
        elif event.kind == "graph_result":
            result = body.get("result")
            if not agreement:
                items += _judged(event, whole)
            items.append(_item("result", event, result=result if result in ("passed", "failed", "stopped") else None,
                               **_reason(body)))
        elif event.kind == "run_closed":
            items.append(_item("run_closed", event))
    return items


def _graph(nodes: tuple | None) -> list | None:
    """The lane's graph as declared, as plain names: enough to draw the path. None when it is not known."""
    if nodes is None:
        return None

    def one(node) -> dict:
        if isinstance(node, StageNode):
            return {"stage": _plain_name(node.stage)}
        if isinstance(node, Fail):
            return {"fail": plain_title(node.reason)}
        if isinstance(node, Loop):
            return {"loop": _plain_name(node.name), "max": node.max if isinstance(node.max, int) else
                    _plain_name(node.max), "body": [one(each) for part in node.body
                                                  for each in (part.nodes if isinstance(part, Together) else (part,))],
                    "until": [_plain_name(node.until[0]), _plain_name(node.until[1])]}
        if isinstance(node, Choice):
            return {"choice": _plain_name(node.loop),
                    **{name: [one(each) for each in branch] for name, branch in node.branches()}}
        return {}
    return [one(each) for node in nodes for each in (node.nodes if isinstance(node, Together) else (node,))]


def _readers(named: list | None, events: list[Event]) -> int:
    """How many readers an agreement run has: as its run_started names them, else as many read stages as it ran."""
    if named is not None:
        return len(named)
    return len({each.body.get("stage") for each in events if each.kind == "stage_started"
                and isinstance(each.body.get("stage"), str) and re.fullmatch(r"read-[1-9][0-9]*", each.body["stage"])})


def _agreeing(events: list[Event], agreement: bool) -> bool:
    started = next((each.body for each in events if each.kind == "run_started"), {})
    return agreement or isinstance(started.get("agree"), dict) or "writer" in started


def _all_items(events: list[Event], sources: Sources, *, agreement: bool) -> list[dict]:
    """Every item of the run, the size line last when there is one."""
    items = _items(events, sources, agreement=_agreeing(events, agreement))
    if sources.size:
        last = events[-1] if events else Event(0, "", "", {})
        items.append({"kind": "size", "seq": last.seq, "at": last.at, "text": plain_text(sources.size, 400)})
    return items


Place = tuple[int, int]   # where an item stands: its event's seq, and its place among the items of that event


def placed(items: list[dict]) -> list[tuple[Place, dict]]:
    """Each item with its place. Items of one event stand together, so places only grow."""
    made, count = [], (0, 0)
    for item in items:
        count = (item["seq"], count[1] + 1 if count[0] == item["seq"] else 0)
        made.append((count, item))
    return made


def items_of(events: list[Event], sources: Sources, *, agreement: bool = False, from_run: list[Event] | None = None
             ) -> list[dict]:
    """The items of these events, as export() makes them, without the size line. from_run is the whole run's events
    when these are a later part of it beginning at a worker stage's start, so that an agreement run is known."""
    return _items(events, sources, agreement=_agreeing(from_run if from_run is not None else events, agreement),
                  whole=from_run)


def items_after(events: list[Event], sources: Sources = Sources(), *, after: int | Place,
                agreement: bool = False) -> list[tuple[Place, dict]]:
    """The items past `after`, each with its place, exactly as export() gives them. `after` is a place, or an event's
    seq for everything of that event and before. A worker stage's actions are its items as they are read: those
    given since the last time come next, in their places, so a stream of these is one export's items in order."""
    after = (after, 1 << 62) if isinstance(after, int) else after
    return [(place, item) for place, item in placed(_all_items(events, sources, agreement=agreement)) if place > after]


def export(run, events: list[Event], *, title: str | None, body: str | None, forge: str | None,
           graph: tuple | None, sources: Sources = Sources(), agreement: bool = False,
           chain: Chain | None = None, lane: object = None) -> dict:
    """A run's whole story as the replay page reads it. graph is the lane's parsed graph when it is the one the run
    ran (its hash matches), else None. An agreement run (the caller says so, or its run_started names readers) has
    counts only: no reader's actions or summary, no case and no answer. lane is the lane as its file has it now, for
    the limits that no run records."""
    started = next((each.body for each in events if each.kind == "run_started"), {})
    agree = started.get("agree") if isinstance(started.get("agree"), dict) else None
    named = agree.get("readers") if agree is not None and isinstance(agree.get("readers"), list) else None
    agreement = agreement or agree is not None
    budgets = next((each.body.get("budgets") for each in events if each.kind == "run_started"), None)
    budgets = budgets if isinstance(budgets, dict) else {}
    prepared = next((each.body.get("output") for each in events if each.kind == "stage_finished"
                     and each.body.get("stage") == "prepare" and isinstance(each.body.get("output"), dict)), {})
    branch = prepared.get("branch")
    items = _all_items(events, sources, agreement=agreement)
    ended = next((each for each in reversed(items) if each["kind"] == "result"), None)
    later_feedback = ended is not None and any(each["kind"] == "feedback" and each["seq"] > ended["seq"]
                                               for each in items)
    if later_feedback:
        ended = None
    finished = [each for each in items if each["kind"] == "stage_finished"]
    pull = next((each["pull_request"] for each in reversed(finished) if each.get("pull_request")), None)
    stamps = [each.at for each in events]
    try:
        wall = (datetime.fromisoformat(stamps[-1]) - datetime.fromisoformat(stamps[0])).total_seconds()
    except (IndexError, ValueError, TypeError):
        wall = None
    run_part = {"id": run.run_id, "ticket": run.ticket, "title": plain_title(title), "body": plain_text(body),
                "lane": run.lane, "forge": _plain_name(forge),
                "branch": plain_title(branch) if isinstance(branch, str) else None, "pull_request": pull,
                "result": ended["result"] if ended else None, "reason": ended["reason"] if ended else None,
                "stage": ended["stage"] if ended else None, "signal": ended["signal"] if ended else None,
                "fail": ended["fail"] if ended else None,
                "readers": _readers(named, events) if agreement else None,
                "models": [_plain_name(each) for each in named] if agreement and named is not None else None,
                "also_met": _also_met(events) if ended and ended["result"] == "passed" else None,
                **_gate_made(events, passed=bool(ended and ended["result"] == "passed")),
                "kind": run_kind(run.ticket, agreement), **_checked(events),
                "lessons": lessons_short(prepared.get("lessons_hash")),
                "no_further": _no_further(events) if ended and ended["result"] == "failed" and not agreement else None}
    totals = {"wall_s": round(wall, 1) if wall is not None else None,
              "cost_usd": round(sum(each["cost_usd"] or 0 for each in finished), 6),
              "iterations": max((each["iteration"] or 0 for each in finished), default=0),
              "rounds": 1 + sum(1 for each in items if each["kind"] == "feedback")}
    return {"schema": EXPORT_SCHEMA, "source": "recorded", "run": run_part, "graph": _graph(graph),
            "budgets": _limits(budgets, events), "limits": _held(budgets, lane, agreement), "items": items, "totals": totals,
            "ledger": chained(chain)}


def _limits(budgets: dict, events: list[Event]) -> dict:
    """The run's budgets, with ticket_usd as the owner last allowed it."""
    said = {key: _number(budgets.get(key)) for key in _BUDGETS}
    raised = [usd for event in events if event.kind == "allowed" and (usd := _number(event.body.get("usd"))) is not None]
    return {**said, "ticket_usd": max(raised)} if raised else said


def _no_further(events: list[Event]) -> str | None:
    from . import progress   # here, as in _judged
    return progress.seen(events)


def _held(budgets: dict, lane: object, agreement: bool) -> dict:
    """What may stop or hold back a run besides its budgets. What the run recorded is given as it was; the caps of single
    stages and the wait for the network are the lane's as its file has them now, null or empty for a lane not known."""
    from . import progress   # here, as in _judged
    from .context import NEAR

    def of(*names: str) -> object:
        found = lane
        for name in names:
            found = getattr(found, name, None)
        return found
    one = {"recheck": of("agree", "recheck", "usd"), "explain": of("agree", "explain", "usd"),
           "write_cases": of("agree", "writer", "usd"), "review": of("quality", "review", "usd"),
           "review_whole": of("quality", "review", "whole_usd"), "sabotage": of("sabotage", "usd"),
           "draft_lessons": of("lessons", "usd")}
    return {"ticket_usd": _number(budgets.get("ticket_usd")),
            "cap": budgets["cap"] if budgets.get("cap") in ("engine", "meter") else None,
            "auto_raise": budgets.get("auto_raise") is True, "near": NEAR,
            "no_further": None if agreement else progress.MOST,
            "stages": {stage: usd for stage, said in one.items() if (usd := _number(said)) is not None},
            "tries": _int(of("sabotage", "sample")), "wait_minutes": _int(of("network", "wait_minutes")),
            "reruns": _int(of("network", "reruns")), "file_lines": _int(of("quality", "size", "file_lines")),
            "added_lines": _int(of("review", "max_added_lines"))}


def chained(chain: Chain | None) -> dict | None:
    """The ledger's chain as an export holds it; None for a ledger that has none yet."""
    if chain is None or not chain.present:
        return None
    return {"intact": chain.intact, "links": chain.links, "head": chain.head}


def _ids(value: object) -> list[str] | None:
    return [each for each in value if isinstance(each, str) and _plain_name(each) == each] \
        if isinstance(value, list) else None


def _gate_made(events: list[Event], *, passed: bool) -> dict:
    """What the run's gate carried from earlier tickets and left out, as plain ids (never the owner's reason for
    leaving any out), and on a pass the criteria for a person to judge and whether it was delivered without the
    project's own CI deciding it. None for what a run did not record."""
    intake = next((each.body.get("output") or {} for each in reversed(events) if each.kind == "stage_finished"
                   and each.body.get("stage") == "intake" and each.body.get("signal") == "accepted"), {})
    result = next((each.body for each in reversed(events) if each.kind == "graph_result"), {})
    delivered = next((each.body.get("output") or {} for each in reversed(events) if each.kind == "stage_finished"
                      and each.body.get("stage") == "deliver"), {})
    return {"carried": _ids(intake.get("carried")), "carried_from": _ids(intake.get("carried_from")),
            "left_out": _ids(intake.get("left_out")), "by_person": _ids(result.get("by_person")) if passed else None,
            "without_ci": delivered.get("waited_for_ci") is False if passed else None,
            "judged": judge_line(summarise(events)) if any(each.kind == "run_started"
                                                         and isinstance(each.body.get("judge"), dict)
                                                         for each in events) else None}


def run_kind(ticket: str, agreement: bool) -> str:
    """What kind of run this is, in the words the dashboard's key explains: ticket (a worker builds a ticket),
    agreement (readers agree one chunk), case writer (a model writes the cases an agreement lane is short of), pool (readers agree several chunks at once), judge (the hidden tests judge
    a branch with no worker), stubs (the hidden tests are tried against stub programs) or verdict (a person's
    verdict, recorded). Told apart by the ticket the run is named after, as the commands name them."""
    if agreement and ticket == "case-writer":
        return "case writer"
    if agreement:
        return "pool" if ticket == "pool" else "agreement"
    return ticket if ticket in ("judge", "stubs", "verdict") else "ticket"


def _checked(events: list[Event]) -> dict:
    """The gate's criteria that the stubs record the run started on did not prove, as plain ids, and when the run
    stopped as carried_suspect each chunk to agree whole with how many of its tests failed. None for what a run did
    not record. Read from the events directly, so that a body of an odd shape is left out rather than raising."""
    gate = proved = suspect = None
    for event in events:
        body = event.body if isinstance(event.body, dict) else {}
        output = body.get("output") if isinstance(body.get("output"), dict) else {}
        if event.kind == "stage_finished" and body.get("stage") == "intake" and body.get("signal") == "accepted" \
                and isinstance(output.get("gate"), list):
            gate = _ids(output["gate"])
        elif event.kind == "stubs_record":
            proved = _ids(body.get("proved"))
        elif event.kind == "run_started":
            suspect = None
        elif event.kind == "carried_suspect" and isinstance(body.get("chunks"), dict):
            suspect = {name: count for name, count in body["chunks"].items() if isinstance(name, str)
                       and _plain_name(name) == name and _int(count) is not None}
    unproved = [each for each in gate if each not in proved] if gate is not None and proved is not None else None
    return {"unproved": unproved, "suspect": suspect or None}


def _also_met(events: list[Event]) -> list[str] | None:
    """A passed run's criteria outside its gate that the work also meets, as plain ids; None for a run that
    recorded none (an agreement run, or one from before the list was kept)."""
    result = next((each.body for each in reversed(events) if each.kind == "graph_result"), {})
    listed = result.get("also_met")
    if not isinstance(listed, list):
        return None
    return [each for each in listed if isinstance(each, str) and _plain_name(each) == each]


# For `airlock serve` alone, on this machine: what no export, notification or replay ever holds. The explainer's
# report quotes the spec and case inputs, so it stays on the host that wrote it; a reviewer's findings speak of the
# project's own code, and leave the host only in its pull request. Names, kept true by a test that
# replay.py and notify.py never ask for them.
HOST_ONLY = frozenset({"explanation", "review_notes"})
EXPLANATION_FILE = re.compile(r"explanation-[1-9][0-9]{0,5}(?:-[1-9][0-9]{0,5})?\.md")
NO_EXPLAINER = "This run has no explanation."
EXPLAINING = "The explainer is still at work. Open this again in a minute."


def explanation(events: list[Event]) -> tuple[str | None, str]:
    """The latest explanation of an agreement run, for the live dashboard only: the report's file name, when there
    is one to show, and otherwise one fixed sentence saying why there is none."""
    from .stages.explain import REASONS   # here: the stage's module is heavy
    summary = summarise(events)
    if summary.result is None and summary.rows and summary.rows[-1].stage == "explain" \
            and summary.rows[-1].signal is None:
        return None, EXPLAINING
    said = summary.explained
    if said is None:
        return None, NO_EXPLAINER
    if said.get("explained") is True and isinstance(said.get("file"), str):
        name = said["file"].replace("\\", "/").rsplit("/", 1)[-1]
        if EXPLANATION_FILE.fullmatch(name):
            return name, ""
        return None, NO_EXPLAINER
    reason = said.get("reason")
    return None, f"There is no explanation: {REASONS.get(reason, 'the explainer did not finish') if isinstance(reason, str) else 'the explainer did not finish'}."


NOT_REVIEWED = "This run has no review."


def review_notes(events: list[Event]) -> str:
    """The reviewer's findings on the change and, when it was read in this run, on the whole project, and what
    became of those that went back, for the live dashboard only: plain text, a finding to a paragraph."""
    from . import raised, review   # here: they go by the lane file, which goes by this module
    from .stages.review import REASONS   # here: the stage's module is heavy
    summary = summarise(events)
    parts = []
    for title, said in (("The change", summary.review), ("The whole project", summary.whole)):
        if found := review.lines(said, REASONS):
            parts.append(f"{title}:\n\n" + "\n\n".join(found))
    if ends := raised.run_lines(events):
        parts.append("\n\n".join(ends))
    return "\n\n\n".join(parts) + "\n" if parts else NOT_REVIEWED
