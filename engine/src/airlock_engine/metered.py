"""What a worker on a `cap: meter` lane has spent so far: the meter's own figure, and the stream's estimate for what the
meter cannot have booked yet (airlock-lab design note 2026-12-23-airlock-less-wasted-work-design.md, 1a).

The meter books a model call when its reply ends, so when it is asked, a call still open is in no figure of its. The
stream shows such a call from its first block, priced high on purpose (prices.py). A conversation asks its next call
only once the reply before it has ended, so its latest call is taken as open, and every one before it as booked. A call
that has ended is then counted twice until the next begins and the meter is asked again: high, and never by more than
one call for each conversation."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable

ASK_S = 1        # between asks for what a cut-off worker's last call cost
ASKS = 10        # at most, once it has ended
STILL = 3        # asks in a row with the same figure: nothing more is being booked
SURE = 0.5       # the share of the stream's estimate that must be in the figure: the estimate runs a third high or so


class Count:
    """Fed by the thread that reads the worker's output, and by the watchdog's, which asks the meter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.meter = 0.0        # the meter's latest figure for this worker
        self._streamed = 0.0    # everything the stream's estimate has come to
        self._since = 0.0       # of that, what the meter's latest figure may not hold
        self._latest: dict[str | None, str] = {}    # each conversation's latest call: the worker's own, and any helper's
        self._open: dict[str | None, float] = {}    # and what the stream makes of that call so far
        self._silent = False    # the latest ask went unanswered

    def line(self, usd: float, call: tuple[str | None, str] | None) -> None:
        """A line of the stream added usd to its estimate. `call` is the conversation and the call it belongs to; a
        line that names none goes with the worker's own latest call."""
        with self._lock:
            conversation = call[0] if call is not None else None
            if call is not None and self._latest.get(conversation) != call[1]:
                self._latest[conversation], self._open[conversation] = call[1], 0.0
            self._open[conversation] = self._open.get(conversation, 0.0) + usd
            self._streamed += usd
            self._since += usd

    def asking(self) -> tuple[float, float]:
        """How the stream stands as the meter is about to be asked; handed back with its answer."""
        with self._lock:
            return self._streamed, sum(self._open.values())

    def answered(self, usd: float, asked: tuple[float, float]) -> None:
        """The meter's figure. Calls open when it was asked, and all that came since, are counted on top of it."""
        with self._lock:
            streamed, open_ = asked
            self.meter, self._silent = usd, False
            self._since = open_ + self._streamed - streamed

    def unanswered(self) -> None:
        with self._lock:
            self._silent = True

    def ended(self, usd: float) -> None:
        """The worker has ended and the meter answered: no call is open, and its figure is the whole of it."""
        with self._lock:
            self.meter, self._since, self._silent = usd, 0.0, False

    def cut_off(self, ask: Callable[[], float]) -> None:
        """The worker was stopped in the middle of its work. The meter books the call it was in only once the gateway
        has given that call up, a moment later: it is asked until its figure stands still with that call in it. When it
        never comes, the stream's estimate for the call stays counted: better too high than too low. Raises what `ask`
        raises, with the count as it was."""
        with self._lock:
            before, since = self.meter, self._since
        figure, same = ask(), 1
        for _ in range(ASKS - 1 if since else 0):
            if same >= STILL and figure - before >= SURE * since:
                break
            time.sleep(ASK_S)
            now = ask()
            figure, same = now, same + 1 if now == figure else 1
        with self._lock:
            self.meter, self._silent = figure, False
            self._since = 0.0 if figure - before >= SURE * since else max(before + since - figure, 0.0)

    def usd(self) -> float:
        """What was spent so far. While the meter does not answer, the larger of the stream's own estimate and the
        meter's last figure, as on a lane where nothing better is known."""
        with self._lock:
            return max(self._streamed, self.meter) if self._silent else self.meter + self._since
