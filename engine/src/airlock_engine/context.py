"""What a stage is given: the run so far, and the outside world it may use."""
from __future__ import annotations

import time
from collections.abc import Callable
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
        self.network_reruns = 0         # stages run again in this run after the connection dropped (network.py)
        self.network_gone: str | None = None   # set by a stage that gave up waiting for the network: the run stops

    @property
    def run_key(self) -> str:
        """Names this run to the meter, for all time: a random part made when the run first ran on a metered lane,
        and the run id. A project made again counts its runs from 1 again; the meter keeps its totals."""
        if self.meter_key is None:
            raise RuntimeError(f"run {self.run_id} has no meter key")
        return self.meter_key + ":" + self.run_id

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
