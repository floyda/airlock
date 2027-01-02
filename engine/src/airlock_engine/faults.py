"""Faults: something other than the work failing. Each kind has one fixed response."""
from __future__ import annotations

from dataclasses import dataclass


UNREACHABLE = ("no model call was answered: most likely the model's host could not be reached from the sandbox "
               "(a connection reset, or no connection at all). Check the gateway's network and trust settings: on a "
               "network that intercepts TLS, the gateway's additional_ca_bundle must hold the network's certificate "
               "authority (docs/operating.md)")


class Fault(Exception):
    """Raised by a stage that could not do its job because something outside the work failed."""

    def __init__(self, kind: str, detail: str = "", *, ended_by: str | None = None, output: dict | None = None) -> None:
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail
        self.ended_by = ended_by   # for a worker stage: budget, health, time, heartbeat, denied, refused or crash
        self.output = output or {}   # what the stage has to record all the same, kept with what it had spent


REFUSED = "refused"   # why a stage has nothing to show, in every stage that runs a model: the model declined


def declined(what: str, model: object) -> str:
    """The fixed words for a model that declined, with the model the lane names. Never the model's own."""
    return f"the model declined to {what}" + (f" ({model})" if isinstance(model, str) else "")


def why_not(output: dict, reasons: dict[str, str], otherwise: str) -> str:
    """Why a stage has nothing to show, from its fixed reasons; when its model declined, with the model's name, since
    the owner may want another."""
    said = reasons.get(output.get("reason"), otherwise)
    model = output.get("model")
    return f"{said} ({model})" if output.get("reason") == REFUSED and isinstance(model, str) else said


DETAIL_MAX = 2000   # the most of an error's words a fault keeps


def whole(exc: BaseException, otherwise: str = "") -> str:
    """All of an error's words on one line, its lines joined, cut only past DETAIL_MAX. An error of several lines
    (OpenShell's, for one) says what went wrong after its first line."""
    text = " ".join(line.strip() for line in str(exc).splitlines() if line.strip()) or otherwise or type(exc).__name__
    return text if len(text) <= DETAIL_MAX else text[:DETAIL_MAX - 3] + "..."


@dataclass(frozen=True)
class Response:
    action: str      # retry the stage | fresh_worker: restart the iteration with a new worker | stop | fail
    limit: int = 0   # how many times, for retry and fresh_worker


# A worker ended for want of a heartbeat (ended_by: heartbeat) is most often a laptop that slept, not a worker
# gone wrong: it has fresh workers of its own, this many a ticket, and does not draw on the two below. After them
# the run stops for a person, and can be resumed; it never fails the ticket.
SLEEPS = 5

RESPONSES: dict[str, Response] = {
    # The two share one count: at most two fresh-worker restarts in a run.
    "worker_lost": Response("fresh_worker", 2),      # the worker sandbox was lost, or was ended from inside
    "worker_crashed": Response("fresh_worker", 2),   # Claude Code ended without a result, or its output was unreadable
    "sandbox_failed": Response("retry", 2),          # a sandbox failed to start or was lost, or validation ran past its limit
    "forge_unreachable": Response("stop"),           # the forge adapter has already retried the failed call
    "login_rejected": Response("stop"),              # never retried automatically
    # The forge turned a push down (git's --porcelain flags the ref "!"): its answer, so never retried. Most often the
    # branch there has commits the run did not make, such as an old pull request on a branch of the same name.
    "push_refused": Response("stop"),
    "usage_limit": Response("stop"),
    # A ticket's worker was refused by its model: a fresh worker would most likely be refused again.
    "model_refused": Response("stop"),
    # The reviewer was: nothing is delivered unreviewed, so the ticket is handed back.
    "review_refused": Response("fail"),
    "holdouts_faulty": Response("stop"),             # a fault in the hidden tests, not in the work
    "secret_in_repo": Response("stop"),              # the credential was found in a repo copied out of a worker
    "misconfigured": Response("stop"),               # the lane names something that is not there
    # pipelines: gate: the pipeline did not finish in time, was cancelled or skipped, or GitLab could not be asked.
    # A resume asks about the same pipeline again; it never passes or fails the attempt.
    "pipeline_unfinished": Response("stop"),
    # An agreement lane's scenarios could not be written from its agreed answers; the hidden tests are as they were.
    "scenarios_invalid": Response("fail"),
    # The sample showed that the map left out a test whose answer changed: nothing the map left out is carried. The same
    # command agrees the run's other chunks again, and those marks are not used again.
    "map_wrong": Response("fail"),
    # A scenario it wrote passed a stub it may not: too weak to judge a build. The hidden tests are as they were.
    "scenarios_weak": Response("fail"),
    # Every hidden test an attempt failed was carried by recheck and never read again: the test may be wrong, so the
    # worker is not sent round. Agree the chunks whole, then run the ticket again.
    "carried_suspect": Response("stop"),
    "budget_spent": Response("fail"),
    "over_budget": Response("fail"),                 # the watchdog or the meter stopped a worker for spend
    "model_unreachable": Response("stop"),           # a worker or reader ran with no model call answered
    # A worker's own output shows it lost its connection part way. The runner waits for the network and runs the
    # stage again, network.reruns times a run on its own count (runner.py, network.py); after them, it stops. It never
    # fails or hands back, and it never draws on the fresh-worker restarts.
    "connection_lost": Response("stop"),
    # A reader that ran and wrote no answer at all has not read the spec: run once more, then stop. Never compared.
    "reader_failed": Response("retry", 1),
    # A writer of test cases that ran and gave none that can be used: run once more, then stop. No reader has started.
    "writer_failed": Response("retry", 1),
    "meter_unreachable": Response("stop"),           # the meter is registered at the gateway but not answering
    "daily_limit": Response("stop"),                 # the meter's daily limit is reached; resumable
    "meter_fault": Response("stop"),                 # the meter could not count or book a call; it refuses the run until restarted
}
