"""What a stage is given: the run so far, and the outside world it may use."""
from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from airlock_sandbox import paths

from . import network, tickets
from .forge import Forge
from .lanes import Joint, Lane
from .ledger import Ledger


@dataclass
class Services:
    sandboxes: object   # open_worker(...), validate(...), delete(name), names(); see sandboxes.Real
    forge: Forge
    meter: object | None = None   # the meter's control client, for a lane with cap: meter; None means meter.client
    sleep: Callable[[float], None] = time.sleep   # for a stage that waits on the forge: the pipeline stage
    clock: Callable[[], float] = time.monotonic
    # Whether a host answers now, for a run that lost its connection: looked up when called, so a test can stand in.
    reach: Callable[[str], bool] = lambda host: network.reachable(host)


NEAR = 0.8   # the share of its limit at which a run tells its owner
STRETCH = 5  # how many times its setting the cap of a reviewer or a saboteur may come to under auto_raise
AUTO = "auto_raise"   # in an `allowed` event's `by`: the lane's own setting allowed it, and not its owner


def allowed(events: list) -> float:
    """The most the run has been allowed in all: by its owner, with `airlock allow` or `--usd`, or by the lane's
    auto_raise; 0 for nothing."""
    given = [event.body.get("usd") for event in events if event.kind == "allowed"]
    return max((float(usd) for usd in given if isinstance(usd, (int, float)) and not isinstance(usd, bool)), default=0.0)


def by_owner(events: list) -> bool:
    """Whether the owner gave the run a limit of its own: then it holds, and auto_raise goes no further."""
    return any(event.kind == "allowed" and event.body.get("by") != AUTO for event in events)


class CalledOff(Exception):
    """A stage was ended because another that worked beside it ended the run. Not a fault of its own."""


class Tally:
    """What stages that work side by side share: the run's spend, and the counts of its restarts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.settled = 0.0                    # dollars in stages that have ended
        self.at_work: list[Context] = []      # the stages working side by side now; empty when one works alone
        self.by_sandbox = 0.0                 # what the meter counted for them, each by its own sandbox
        self.fresh_restarts = 0
        self.sleeps = 0                       # fresh workers after a heartbeat ended one: faults.SLEEPS a ticket
        self.network_reruns = 0               # stages run again in this run after the connection dropped
        self._reserved: dict[int, float] = {}   # dollars kept for a stage with a cap of its own, by its context
        self._seen: dict[str, float] = {}     # what happened to a stage, and when it was last counted
        self.allowed = 0.0                    # the limit the owner gave this run alone, when they gave one
        self.by_owner = False                 # and whether it was the owner's word, not the lane's auto_raise
        self.warned = 0.0                     # the limit the owner was last told the run is near

    def settle(self, usd: float, ctx: Context | None = None) -> None:
        """A stage has ended, and spent this much. Beside others, its cost moves here from the stages at work in one
        step, so that none of them counts it twice, or not at all."""
        with self._lock:
            if ctx is not None and ctx.apart:
                ctx.stage_cost = None
            self.settled += usd
            self._reserved.pop(id(ctx), None)

    def spent(self, but: Context) -> float:
        """Dollars in the stages that have ended and in those at work now, all but this one."""
        with self._lock:
            return self.settled + sum(float(cost()) for each in list(self.at_work)
                                      if each is not but and (cost := each.stage_cost) is not None)

    def reserve(self, usd: float, limit: float, ctx: Context) -> bool:
        """Keep dollars for a stage that works under a cap of its own, when that many are left of the run's limit
        beside what others have spent or kept. The run's limit then holds however many such stages work at once."""
        with self._lock:
            others = sum(kept for key, kept in self._reserved.items() if key != id(ctx))
            if limit - self.settled - others < usd:
                return False
            self._reserved[id(ctx)] = usd
            return True

    def metered(self, usd: float) -> None:
        with self._lock:
            self.by_sandbox += usd

    def first(self, what: str, ctx: Context) -> bool:
        """Whether this is the first stage to meet `what`. A connection that drops, or a machine that sleeps, ends
        every stage at work at that moment: it is counted once, not once for each. Asked when it is to be counted."""
        with self._lock:
            if ctx.began < self._seen.get(what, float("-inf")):
                return False
            self._seen[what] = ctx.services.clock()
            return True

    def counted(self, what: str, ctx: Context) -> bool:
        """Whether a stage that worked beside this one has already been counted for the same `what`."""
        with self._lock:
            return ctx.began < self._seen.get(what, float("-inf"))


class Turns:
    """Sandboxes opened one at a time, in the stages' order: opening one also sets up the gateway's provider, which
    two at once would do over each other."""

    def __init__(self, count: int) -> None:
        self._opened = [threading.Event() for _ in range(count)]
        self._lock = threading.Lock()

    @contextmanager
    def take(self, place: int) -> Iterator[None]:
        if place:
            self._opened[place - 1].wait()
        try:
            with self._lock:
                yield
        finally:
            self.over(place)

    def over(self, place: int) -> None:
        """The stage has opened its sandbox, or ended without: the next need not wait for it."""
        self._opened[place].set()


class Context:
    """One run. Stages read earlier stages' outputs from it and leave their own to the runner to record."""

    def __init__(self, *, run_id: str, lane: Lane | Joint, ticket_path: Path, folder: Path, ledger: Ledger,
                 services: Services, base_image: str = paths.DEFAULT_IMAGE) -> None:
        self.run_id = run_id
        self.lane = lane
        self.ticket_path = ticket_path
        self.folder = folder            # .airlock/runs/<run id>
        self.ledger = ledger
        self.services = services
        self.base_image = base_image    # the base image the lane file goes by: its base_image, else the default
        self.signals: dict[tuple[str, int], str] = {}    # (stage, iteration) -> its latest signal
        self.outputs: dict[tuple[str, int], dict] = {}   # (stage, iteration) -> its latest output
        self.session = None             # the open worker session, if there is one
        self.session_id: str | None = None   # Claude Code's id for the conversation in it
        self.session_cost = 0.0         # the running cost that conversation last reported
        self.session_rounds = 0         # iterations that conversation has worked
        self.spec_given: dict = {}      # which spec that sandbox was handed: spec_hash and spec_commit
        self.seq = 0                    # the number of the current stage's stage_started event
        self.iteration = 0              # 0 outside a loop
        self.plan: dict = {}            # what a stage's `given` decided, for its `run`
        self.ending: str | None = None  # how the loop ended whose choice branch is being walked
        self.rounds: list[int] = [1]    # the first iteration of each round: 1, then one for each time feedback was given
        self.feedback: tuple[tuple[int, str], ...] = ()   # each later round's number and the owner's text for it
        self.spent = 0.0                # dollars the run had spent when the current stage began
        self.stage_cost: Callable[[], float] | None = None   # a worker stage's spend so far, while its worker runs
        self.stage_searches: Callable[[], int] | None = None   # and the web searches it has made
        self.metered: float | None = None   # what the meter counted for the worker stage that just ran
        # The meter's total for the run as far as the ledger has it: the next worker stage counts from here, so
        # what the meter books between two stages lands in the second. None on a lane without the meter.
        self.meter_last: float | None = None
        self.meter_key: str | None = None   # a metered run's own random part of its key, kept in the ledger
        self.product: tuple[str, ...] = ()   # the ticket lanes whose delivered criteria this run carries
        self.judging: dict = {}         # `airlock judge`: the gate it judges, and the run whose branch, if any
        self.config = None              # an agreement run's lane file, for its judge stage, which starts judge runs
        self.given: Services | None = None   # the services the run was started with, if any, for those judge runs
        self.notifier = None            # notify.Notifier when the lane file names a receiver: told of each event
        self.chunks: tuple[str, ...] = ()   # a pool's chunks, in name order; empty for a run of one chunk (pool.py)
        self.batch = None               # scenarios.Batch: what this `airlock run` wrote into the hidden tests
        self.tally = Tally()            # the run's spend and restarts, shared by stages that work side by side
        self.began = 0.0                # when the current stage began, by services.clock
        self.called_off = False         # a stage beside this one ended the run: this one is to end too
        self.saving = None              # unfinished.Saving: what was taken out of the sandbox of a worker a limit stopped
        self.dog = None                 # the watchdog of the worker now running, to stop it by
        self._turn: tuple[Turns, int] | None = None   # beside others: whose turn it is to open a sandbox
        self.network_gone: str | None = None   # set by a stage that gave up waiting for the network: the run stops

    @property
    def run_key(self) -> str:
        """Names this run to the meter, for all time: a random part made when the run first ran on a metered lane,
        and the run id. A project made again counts its runs from 1 again; the meter keeps its totals."""
        if self.meter_key is None:
            raise RuntimeError(f"run {self.run_id} has no meter key")
        return self.meter_key + ":" + self.run_id

    def limit(self) -> float:
        """What the run may spend in all: the lane's ticket_usd, or what the run has been allowed since, by its owner or
        by the lane's auto_raise, as the ledger has it now; never above the lane's hard_usd."""
        budgets = self.lane.budgets
        events = self.ledger.events(self.run_id)
        self.tally.allowed, self.tally.by_owner = allowed(events), by_owner(events)
        return max(budgets.ticket_usd, min(self.tally.allowed, budgets.hard()))

    def most(self) -> float:
        """What the run may come to with nobody asked: its limit, or the lane's hard_usd where auto_raise will raise it."""
        limit, budgets = self.limit(), self.lane.budgets
        return limit if self.tally.by_owner else max(limit, budgets.most())

    def near(self, spent: float, left: Callable[[], int | None]) -> None:
        """Tell the owner, once for each limit, that the run has spent most of it, while there is time to allow more.
        With auto_raise the limit goes up to hard_usd at that moment, and the owner is told that it did, once in all.
        `left` counts the cases still to be agreed, asked only when there is something to tell."""
        tally = self.tally
        known = max(self.lane.budgets.ticket_usd, tally.allowed)
        if spent < NEAR * known or tally.warned >= known:
            return   # asked at every line of a worker's output, so the ledger is read only when there may be news
        limit, most = self.limit(), self.most()
        with tally._lock:
            if spent < NEAR * limit or tally.warned >= limit:
                return
            tally.warned = most
        said = {"spent_usd": round(spent, 2), "limit_usd": limit, "most_usd": self.lane.budgets.hard()}
        if most > limit:
            self.event("allowed", {"usd": most, "by": AUTO, "from_usd": limit})   # first: a run killed in between is not left at the old one
            tally.allowed, said["raised"] = most, True
        self.event("limit_near", {**said, "cases_left": left()})

    @property
    def network_reruns(self) -> int:
        """Stages run again in this run after the connection dropped (network.py)."""
        return self.tally.network_reruns

    @network_reruns.setter
    def network_reruns(self, count: int) -> None:
        self.tally.network_reruns = count

    # Stages side by side: each has a context of its own, with its own sandbox, and shares the run's record.

    def beside(self, turns: Turns, place: int) -> Context:
        """A context for one of several stages that work at once."""
        made = copy.copy(self)
        made.session, made.session_id, made.session_cost, made.session_rounds = None, None, 0.0, 0
        made.plan, made.spec_given = {}, {}
        made.stage_cost = made.stage_searches = made.metered = made.dog = None
        made.called_off = False
        made._turn = (turns, place)
        return made

    @property
    def apart(self) -> bool:
        """Whether this stage works beside others, so that its spend must be told from theirs."""
        return self._turn is not None

    def others(self) -> float:
        """Dollars spent by other stages since this one began: those beside it, still at work or ended since."""
        if not self.apart:
            return 0.0
        return self.tally.spent(self) - self.spent

    @contextmanager
    def opening(self) -> Iterator[None]:
        """Held while a sandbox is opened: beside others, in turn. Raises CalledOff when there is no more need."""
        if self._turn is None:
            yield
            return
        turns, place = self._turn
        with turns.take(place):
            self.check()
            yield

    def call_off(self) -> None:
        """End this stage from another thread: its worker is stopped now, or as soon as it would start."""
        self.called_off = True
        if (dog := self.dog) is not None:
            dog.trip("called_off")

    def check(self) -> None:
        if self.called_off:
            raise CalledOff()

    def ticket(self) -> tickets.Ticket:
        return tickets.load(self.ticket_path)

    def out(self, stage: str) -> dict:
        """This iteration's output of that stage, else its output from before the loop."""
        for key in ((stage, self.iteration), (stage, 0)):
            if key in self.outputs:
                return self.outputs[key]
        raise KeyError(f"stage {stage} has no output yet")

    def event(self, kind: str, body: dict) -> int:
        seq = self.ledger.add(self.run_id, kind, body)
        if self.notifier is not None:
            self.notifier.after(self, seq, kind, body)   # only once the ledger has it; never raises
        return seq

    def stage_dir(self) -> Path:
        """Where the current stage keeps its files."""
        path = self.folder / f"stage-{self.seq}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def drop_session(self) -> None:
        """Close the worker sandbox, if there is one, and forget its conversation."""
        if self.session is not None:
            try:
                self.session.close()
            except Exception as exc:
                # Resume and the sweep of recorded sandbox names catch one that would not close. Only the type is kept.
                self.event("session_close_failed", {"error": type(exc).__name__})
        self.session, self.session_id, self.session_cost, self.session_rounds = None, None, 0.0, 0
