"""Watches a worker while it runs: what the stage has spent and whether its sandbox is alive, and keeps the
sandbox's heartbeat going. When a check trips it stops the worker, and says which check it was. A stop that
does not work is tried again on every tick until it does or the block ends, and no heartbeat is sent after a
trip, so the sandbox's own supervisor ends whatever is left two minutes on."""
from __future__ import annotations

import sys
import threading
from collections.abc import Callable

PATIENCE_S = 130   # the longest a block waits at its end for a stop that is on its way, the taking out of work included
TICK_S = 30   # the health check and the heartbeat share this; spend is checked as each line arrives


class Watchdog:
    def __init__(self, *, limit_usd: float, spent: Callable[[], float], healthy: Callable[[], bool],
                 beat: Callable[[], None], stop: Callable[[], None], tick_s: float = TICK_S,
                 more: Callable[[], float] | None = None) -> None:
        self._limit, self._spent, self._healthy, self._beat, self._stop = limit_usd, spent, healthy, beat, stop
        self._more = more   # the limit as it is now, asked before a stop for spend: the owner may have raised it
        self._tick_s = tick_s
        self._lock = threading.Lock()
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self.tripped: str | None = None   # budget or health, once a check has stopped the worker
        self.reached = 0.0                   # and for budget, the spend that did it
        self.stopped = False              # the stop has worked: the worker is gone
        self.attempts = 0                 # stops tried, the one that worked included
        self._stopping = threading.Lock()   # held by the one stop in flight

    def __enter__(self) -> Watchdog:
        self._tick()          # the first heartbeat goes before the worker starts
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._over.set()
        # A tick may be part-way through a slow call; it is a daemon and does nothing more once it returns. A stop it is
        # part-way through is waited for: what it takes out of the sandbox is needed next.
        self._thread.join(5 if self.tripped is None else PATIENCE_S)

    def spending(self) -> None:
        """Check the budget now. Called as each line of the worker's output arrives."""
        spent = self._spent()
        if spent >= self._limit:
            if self._more is not None:
                self._limit = self._more()
                if (spent := self._spent()) < self._limit:
                    return
            self._trip("budget", spent)

    def trip(self, why: str) -> None:
        """Stop the worker for a reason of the caller's own, as a check would. Only the first trip counts."""
        self._trip(why)

    def _loop(self) -> None:
        while not self._over.wait(self._tick_s):
            self._tick()

    def _tick(self) -> None:
        if self.tripped is not None:
            if not self.stopped:
                self._try_stop()
            return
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

    def _trip(self, why: str, spent: float = 0.0) -> None:
        with self._lock:
            if self.tripped is not None or self._over.is_set():
                return
            self.tripped, self.reached = why, spent
        self._try_stop()

    def _try_stop(self) -> None:
        """One attempt to stop the worker; `stop` raises while the worker is not gone. One attempt at a time."""
        if not self._stopping.acquire(blocking=False):
            return
        try:
            self.attempts += 1
            self._stop()
            self.stopped = True
        except Exception as exc:
            print(f"airlock: the worker could not be stopped yet ({self.tripped}: {type(exc).__name__}: "
                  f"{str(exc)[:200]}); trying again on the next tick", file=sys.stderr)
        finally:
            self._stopping.release()
