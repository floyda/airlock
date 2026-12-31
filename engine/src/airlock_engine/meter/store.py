"""What the meter remembers: dollars by day, run and sandbox, and each sandbox's last heartbeat, in a small
SQLite file, so that a restart of the meter loses nothing. Its two settings, the daily limit and the burn rate worth a
message, are in a JSON file beside it that is read afresh on every question, so a change takes effect at once."""
from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS spend (day TEXT NOT NULL, run_key TEXT NOT NULL, sandbox TEXT NOT NULL,
                                  usd REAL NOT NULL, PRIMARY KEY (day, run_key, sandbox)) STRICT;
CREATE TABLE IF NOT EXISTS beats (sandbox TEXT PRIMARY KEY, run_key TEXT NOT NULL, at REAL NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS bookings (at REAL NOT NULL, run_key TEXT NOT NULL, usd REAL NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS told (what TEXT PRIMARY KEY, at REAL NOT NULL) STRICT;
"""
WINDOW_S = 2 * 3600   # how far back the burn rate looks. No allowance is handed out over it, and nothing resets


class ConfigError(Exception):
    """meter.json is there and cannot be used. Never read as "no limit"."""


def _no_constant(token: str) -> None:
    raise ValueError(f"{token} is not a number")


def _limit(value: object) -> float:
    """A cap: a finite number, not below 0. NaN and infinity would each switch a cap off."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("a limit must be a number")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite or value < 0:
        raise ValueError("a limit must be a finite number, not below 0")
    return float(value)


def state_dir() -> Path:
    state = os.environ.get("AIRLOCK_STATE")
    return Path(state) if state else Path.home() / ".local" / "state" / "airlock"


class Store:
    def __init__(self, folder: Path, *, clock: Callable[[], float] = time.time) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self._config = folder / "meter.json"
        self._clock = clock
        self._lock = threading.Lock()   # the service answers from many threads
        self.offset_s = 0.0             # moved only by a meter started with --test-clock
        self._db = sqlite3.connect(folder / "meter.db", isolation_level=None, check_same_thread=False)
        self._db.execute("PRAGMA busy_timeout=1000")

    def _ask(self, sql: str, args: tuple = ()) -> list[tuple]:
        with self._lock:
            self._db.executescript(SCHEMA)   # here, not at start: a damaged file is an error on every question
            return self._db.execute(sql, args).fetchall()

    def now(self) -> float:
        return self._clock() + self.offset_s

    def day(self) -> str:
        """The local calendar day. The daily limit starts again at local midnight."""
        return datetime.fromtimestamp(self.now()).date().isoformat()

    def add(self, run_key: str, sandbox: str, usd: float) -> None:
        if isinstance(usd, bool) or not isinstance(usd, (int, float)) or math.isnan(usd) or usd < 0:
            raise ValueError("spend must be a number, not below 0")   # infinity is allowed: it trips every cap
        now = self.now()
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.execute("BEGIN IMMEDIATE")
            try:   # both or neither: a booking that failed is made again
                self._db.execute("INSERT INTO spend VALUES (?, ?, ?, ?) ON CONFLICT (day, run_key, sandbox) "
                                 "DO UPDATE SET usd = usd + excluded.usd", (self.day(), run_key, sandbox, usd))
                if math.isfinite(usd):   # a cost that could not be worked out trips the caps, and says nothing of speed
                    self._db.execute("INSERT INTO bookings VALUES (?, ?, ?)", (now, run_key, usd))
                self._db.execute("DELETE FROM bookings WHERE at <= ?", (now - WINDOW_S,))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def run_total(self, run_key: str) -> float:
        """Everything a run has spent, on every day and in every sandbox it had."""
        return self._ask("SELECT COALESCE(SUM(usd), 0) FROM spend WHERE run_key = ?", (run_key,))[0][0]

    def sandbox_total(self, run_key: str, sandbox: str) -> float:
        """What a run has spent in one of its sandboxes, on every day."""
        return self._ask("SELECT COALESCE(SUM(usd), 0) FROM spend WHERE run_key = ? AND sandbox = ?",
                         (run_key, sandbox))[0][0]

    def day_total(self) -> float:
        return self._ask("SELECT COALESCE(SUM(usd), 0) FROM spend WHERE day = ?", (self.day(),))[0][0]

    def today(self) -> dict[str, float]:
        return dict(self._ask("SELECT run_key, SUM(usd) FROM spend WHERE day = ? GROUP BY run_key ORDER BY run_key",
                              (self.day(),)))

    def burn(self) -> dict[str, float]:
        """How fast each run is spending, in dollars an hour: what it was booked in the last two hours, halved. The
        fastest first. A reply is booked when it ends, whatever the day."""
        rows = self._ask("SELECT run_key, SUM(usd) FROM bookings WHERE at > ? GROUP BY run_key ORDER BY 2 DESC, 1",
                         (self.now() - WINDOW_S,))
        return {key: usd * 3600 / WINDOW_S for key, usd in rows}

    def burning(self, *, claim: bool = False) -> bool:
        """Whether all runs together burn faster than the owner's figure and nobody has been told so yet. With `claim`
        the caller is the one that tells the owner. Told once for each time the rate goes over: this is asked at every
        heartbeat, and a rate that is back under the figure is forgotten."""
        limit = self.burn_rate()
        over = limit is not None and sum(self.burn().values()) > limit
        if not over:
            self._ask("DELETE FROM told WHERE what = 'burn_rate'")
            return False
        if not claim:
            return not self._ask("SELECT 1 FROM told WHERE what = 'burn_rate'")
        return bool(self._ask("INSERT OR IGNORE INTO told VALUES ('burn_rate', ?) RETURNING 1", (self.now(),)))

    def beat(self, sandbox: str, run_key: str) -> None:
        self._ask("INSERT INTO beats VALUES (?, ?, ?) ON CONFLICT (sandbox) DO UPDATE SET run_key = excluded.run_key, "
                  "at = excluded.at", (sandbox, run_key, self.now()))

    def beat_of(self, sandbox: str) -> tuple[str, float] | None:
        """The run a sandbox was last said to belong to, and how many seconds ago. None: never heard of it."""
        rows = self._ask("SELECT run_key, at FROM beats WHERE sandbox = ?", (sandbox,))
        return (rows[0][0], self.now() - rows[0][1]) if rows else None

    def daily_usd(self) -> float | None:
        """The daily limit, read from the file each time. None when there is no file or it sets none."""
        try:
            text = self._config.read_text()
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:   # ValueError: not text
            raise ConfigError(str(exc)) from None
        try:
            limit = json.loads(text, parse_constant=_no_constant)["daily_usd"]
        except (ValueError, KeyError, TypeError, RecursionError):
            raise ConfigError("meter.json does not hold a daily_usd") from None
        if limit is None:
            return None
        try:
            return _limit(limit)
        except ValueError:
            raise ConfigError("daily_usd must be a finite number, not below 0, or null") from None

    def burn_rate(self) -> float | None:
        """The burn rate worth a message, in dollars an hour. None when the file sets none, or none that can be read: it
        stops nothing, so a file that is damaged is left for the daily limit to refuse."""
        try:
            given = json.loads(self._config.read_text(), parse_constant=_no_constant).get("burn_rate")
            return None if given is None else _limit(given)
        except (OSError, ValueError, AttributeError, RecursionError):
            return None

    def set_daily(self, usd: float | None) -> None:
        """Set the daily limit, and leave the burn rate as it is."""
        self._write(None if usd is None else _limit(usd), self.burn_rate())

    def set_burn_rate(self, usd: float | None) -> None:
        """Set the burn rate worth a message, in dollars an hour, and leave the daily limit as it is. Raises ConfigError,
        and changes nothing, when the daily limit cannot be read."""
        self._write(self.daily_usd(), None if usd is None else _limit(usd))

    def _write(self, daily: float | None, burn: float | None) -> None:
        """Replace the file in one move, so that a reader never sees half of it."""
        temp = self._config.with_name(f".meter.json.{os.getpid()}")
        temp.write_text(json.dumps({"daily_usd": daily, **({"burn_rate": burn} if burn is not None else {})}))
        os.replace(temp, self._config)

    def close(self) -> None:
        with self._lock:
            self._db.close()
