"""Watches a worker while it runs: what the stage has spent and whether its sandbox is alive, and keeps the
sandbox's heartbeat going. When a check trips it stops the worker, once, and says which check it was."""
from __future__ import annotations

import threading
from collections.abc import Callable

TICK_S = 30   # the health check and the heartbeat share this; spend is checked as each line arrives


class Watchdog:
    def __init__(self, *, limit_usd: float, spent: Callable[[], float], healthy: Callable[[], bool],
                 beat: Callable[[], None], stop: Callable[[], None], tick_s: float = TICK_S) -> None:
        self._limit, self._spent, self._healthy, self._beat, self._stop = limit_usd, spent, healthy, beat, stop
        self._tick_s = tick_s
        self._lock = threading.Lock()
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self.tripped: str | None = None   # budget or health, once a check has stopped the worker

    def __enter__(self) -> Watchdog:
        self._tick()          # the first heartbeat goes before the worker starts
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._over.set()
        # A tick may be part-way through a slow call; it is a daemon and does nothing more once it returns.
        self._thread.join(5)

    def spending(self) -> None:
        """Check the budget now. Called as each line of the worker's output arrives."""
        if self._spent() >= self._limit:
            self._trip("budget")

    def trip(self, why: str) -> None:
        """Stop the worker for a reason of the caller's own, as a check would. Only the first trip counts."""
        self._trip(why)

    def _loop(self) -> None:
        while not self._over.wait(self._tick_s):
            self._tick()

    def _tick(self) -> None:
        try:
            self._beat()
        except Exception:
            pass   # a sandbox that cannot be reached is what the health check is for
        self.spending()
        try:
            alive = self._healthy()
        except Exception:
            alive = True   # no answer is not a death; the next tick asks again
        if not alive:
            self._trip("health")

    def _trip(self, why: str) -> None:
        with self._lock:
            if self.tripped is not None or self._over.is_set():
                return
            self.tripped = why
        try:
            self._stop()
        except Exception:
            pass   # the stage ends as tripped either way; a sandbox that would not go is swept later
